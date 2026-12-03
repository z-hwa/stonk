"""Protected Gemini LLM analyst for Taiwan 3-month stock screening using the standard prompt."""

import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import requests

from tw_stock.screener import TwThreeMonthScreener

logger = logging.getLogger("tw_stock.llm_analyst")

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PROMPT_PATH = os.path.join(_PROJECT_ROOT, "prompts", "tw_3m_analyst_prompt.md")
DEFAULT_STATE_PATH = os.path.join(_PROJECT_ROOT, "cache", "_tw_llm_state.json")

_GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
_LOCK = threading.Lock()


def load_standard_prompt(industry: Optional[str] = None, prompt_path: Optional[str] = None) -> str:
    """Load the maintained standard prompt from ``prompts/tw_3m_analyst_prompt.md``."""
    path = prompt_path or DEFAULT_PROMPT_PATH
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()

    marker = "## Prompt 本文"
    if marker in raw:
        raw = raw.split(marker, 1)[1].strip()

    focus = (industry or "").strip() or "（留白，由系統自動配置涵蓋電子、傳產、設備等產業）"
    return raw.replace("{{INDUSTRY_FOCUS}}", focus)


def _compact_pipeline_payload(pipeline: Dict[str, Any]) -> Dict[str, Any]:
    """Keep essential Stage 1 & Stage 2 numbers to bound prompt token usage."""
    s1 = pipeline.get("stage1", {})
    s2 = pipeline.get("stage2", {})
    compact_targets = []
    for t in s2.get("targets", []):
        qm = t.get("quality_metrics", {})
        compact_targets.append(
            {
                "code": t.get("code"),
                "name": t.get("name"),
                "industry": t.get("industry"),
                "valuation": t.get("valuation"),
                "annual_cashflow": t.get("annual_cashflow"),
                "quality_summary": {
                    k: qm.get(k)
                    for k in (
                        "latest_period",
                        "latest_ocf_to_ni_pct",
                        "ttm_ocf_to_ni_pct",
                        "latest_dso_days",
                        "dso_qoq_change_days",
                        "latest_dio_days",
                        "dio_qoq_change_days",
                        "latest_contract_liabilities",
                    )
                },
                "quarterly_history": (qm.get("quarterly_history") or [])[:4],
                "recent_monthly_revenues": (qm.get("recent_monthly_revenues") or [])[:6],
                "supply_chain": t.get("supply_chain"),
                "announcements": (t.get("announcements") or [])[:5],
                "news": [{"pubDate": n.get("pubDate"), "title": n.get("title")} for n in (t.get("news") or [])[:6]],
            }
        )
    return {
        "stage1": {
            "industry_filter": s1.get("industry_filter"),
            "candidates": s1.get("candidates", []),
            "promoted_codes": [c.get("code") for c in s1.get("promoted", [])],
        },
        "stage2": {"targets": compact_targets},
    }


class TwLLMAnalyst:
    """Calls Gemini REST API with daily quota, cooldown, lock, and response caching."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        state_path: Optional[str] = None,
        prompt_path: Optional[str] = None,
    ):
        self.api_key = (os.getenv("GEMINI_API_KEY", "") if api_key is None else api_key).strip()
        self.model = (os.getenv("GEMINI_MODEL", "gemini-3.5-flash") if model is None else model).strip()
        self.daily_limit = int(os.getenv("GEMINI_DAILY_LIMIT", "5"))
        self.min_interval_sec = int(os.getenv("GEMINI_MIN_INTERVAL_SEC", "300"))
        self.cache_hours = float(os.getenv("GEMINI_CACHE_HOURS", "12"))
        self.state_path = state_path or DEFAULT_STATE_PATH
        self.prompt_path = prompt_path or DEFAULT_PROMPT_PATH

    def _load_state(self) -> Dict[str, Any]:
        if not os.path.exists(self.state_path):
            return {"date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "count": 0, "last_call_ts": 0.0, "cache": {}}
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
        except (json.JSONDecodeError, OSError):
            st = {}
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if st.get("date") != today:
            st["date"] = today
            st["count"] = 0
        st.setdefault("last_call_ts", 0.0)
        st.setdefault("cache", {})
        return st

    def _save_state(self, state: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.state_path)), exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.state_path)

    @staticmethod
    def _make_cache_key(industry: Optional[str], compact_data: Dict[str, Any]) -> str:
        promoted = compact_data.get("stage1", {}).get("promoted_codes", [])
        payload_sig = json.dumps(
            {"industry": industry or "", "promoted": promoted, "s2": compact_data.get("stage2")},
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(payload_sig.encode("utf-8")).hexdigest()[:24]

    def analyze(
        self,
        pipeline: Dict[str, Any],
        industry: Optional[str] = None,
        use_cache: bool = True,
    ) -> Dict[str, Any]:
        """
        Run LLM analysis on pre-fetched ``pipeline`` data using the standard prompt.
        Returns dict with keys: ``ok``, ``text``, ``cached``, ``error``, ``usage``.
        """
        if not self.api_key:
            return {
                "ok": False,
                "text": "",
                "cached": False,
                "error": "未設定 GEMINI_API_KEY",
                "usage": {},
            }

        compact = _compact_pipeline_payload(pipeline)
        cache_key = self._make_cache_key(industry, compact)
        prompt_text = load_standard_prompt(industry=industry, prompt_path=self.prompt_path)
        full_input = (
            f"{prompt_text}\n\n"
            "---\n"
            "### 系統已調閱之真實公開市場與財報數據（請嚴格以此數據為準，不可編造數字）\n"
            f"```json\n{json.dumps(compact, ensure_ascii=False, indent=2)}\n```"
        )

        if not _LOCK.acquire(blocking=False):
            return {
                "ok": False,
                "text": "",
                "cached": False,
                "error": "目前已有 LLM 分析正在執行中，請稍候再試。",
                "usage": {},
            }

        try:
            state = self._load_state()
            now_ts = time.time()

            # 1. Cache check (avoids duplicate API cost)
            if use_cache and self.cache_hours > 0 and cache_key in state["cache"]:
                entry = state["cache"][cache_key]
                age_hours = (now_ts - float(entry.get("ts", 0))) / 3600.0
                if age_hours < self.cache_hours and entry.get("text"):
                    return {
                        "ok": True,
                        "text": entry["text"],
                        "cached": True,
                        "error": None,
                        "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                    }

            # 2. Daily quota protection
            if state["count"] >= self.daily_limit:
                return {
                    "ok": False,
                    "text": "",
                    "cached": False,
                    "error": f"已達今日 LLM 呼叫上限 ({state['count']}/{self.daily_limit})，請明日再試或調整 GEMINI_DAILY_LIMIT。",
                    "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                }

            # 3. Cooldown protection
            elapsed = now_ts - float(state.get("last_call_ts", 0.0))
            if state["last_call_ts"] > 0 and elapsed < self.min_interval_sec:
                wait_sec = int(self.min_interval_sec - elapsed)
                return {
                    "ok": False,
                    "text": "",
                    "cached": False,
                    "error": f"API 冷卻保護中，請於 {wait_sec} 秒後再試（避免過度呼叫）。",
                    "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                }

            # Record attempt timestamp & count before network call to prevent burst retries on error
            state["count"] += 1
            state["last_call_ts"] = now_ts
            self._save_state(state)

            url = _GEMINI_API_URL.format(model=self.model)
            body = {
                "contents": [{"parts": [{"text": full_input}]}],
                "generationConfig": {
                    "temperature": 0.2,
                    "maxOutputTokens": 4096,
                },
            }
            resp = requests.post(
                url,
                headers={
                    "x-goog-api-key": self.api_key,
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=60,
            )
            if not resp.ok:
                logger.warning("Gemini API error (%s): %s", resp.status_code, resp.text[:300])
                return {
                    "ok": False,
                    "text": "",
                    "cached": False,
                    "error": f"Gemini API 回應異常 (HTTP {resp.status_code})",
                    "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                }

            data = resp.json()
            candidates = data.get("candidates") or []
            parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
            text = "".join(p.get("text", "") for p in parts).strip()
            if not text:
                return {
                    "ok": False,
                    "text": "",
                    "cached": False,
                    "error": "Gemini API 回傳內容為空",
                    "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                }

            # Prune cache to last 10 entries to keep state file small
            cache_map = state["cache"]
            cache_map[cache_key] = {"ts": now_ts, "text": text}
            if len(cache_map) > 10:
                oldest_keys = sorted(cache_map.keys(), key=lambda k: cache_map[k].get("ts", 0))[:-10]
                for k in oldest_keys:
                    cache_map.pop(k, None)
            self._save_state(state)

            return {
                "ok": True,
                "text": text,
                "cached": False,
                "error": None,
                "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
            }
        except Exception as exc:
            logger.exception("Gemini LLM 呼叫失敗: %s", exc)
            return {
                "ok": False,
                "text": "",
                "cached": False,
                "error": f"LLM 呼叫例外: {type(exc).__name__}: {exc}",
                "usage": {},
            }
        finally:
            _LOCK.release()


def run_tw_llm_analysis(
    industry: Optional[str] = None,
    sync: bool = False,
    limit: int = 10,
    top_k: int = 3,
    use_cache: bool = True,
) -> Dict[str, Any]:
    """Convenience helper: run Stage 1+2 pipeline and pass to ``TwLLMAnalyst``."""
    screener = TwThreeMonthScreener()
    if sync:
        screener.sync_data(industry=industry, sync_market_wide=True, sync_yfinance=True)
    pipeline = screener.run_full_pipeline(
        industry=industry,
        candidate_pool_size=limit,
        promote_top_k=top_k,
        fetch_news=True,
        save_snapshot=True,
    )
    analyst = TwLLMAnalyst()
    llm_res = analyst.analyze(pipeline, industry=industry, use_cache=use_cache)
    return {"pipeline": pipeline, "llm": llm_res}
