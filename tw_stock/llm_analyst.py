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
        fallback_models: Optional[str] = None,
        state_path: Optional[str] = None,
        prompt_path: Optional[str] = None,
    ):
        self.api_key = (os.getenv("GEMINI_API_KEY", "") if api_key is None else api_key).strip()
        self.model = (os.getenv("GEMINI_MODEL", "gemini-3.5-flash") if model is None else model).strip()
        fb_raw = (
            os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite,gemini-3.6-flash")
            if fallback_models is None
            else fallback_models
        )
        self.fallback_models = [
            m.strip() for m in fb_raw.split(",") if m.strip() and m.strip() != self.model
        ]
        self.daily_limit = int(os.getenv("GEMINI_DAILY_LIMIT", "5"))
        self.min_interval_sec = int(os.getenv("GEMINI_MIN_INTERVAL_SEC", "300"))
        self.error_cooldown_sec = int(os.getenv("GEMINI_ERROR_COOLDOWN_SEC", "30"))
        self.cache_hours = float(os.getenv("GEMINI_CACHE_HOURS", "12"))
        self.state_path = state_path or DEFAULT_STATE_PATH
        self.prompt_path = prompt_path or DEFAULT_PROMPT_PATH

    def _load_state(self) -> Dict[str, Any]:
        if not os.path.exists(self.state_path):
            return {
                "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "count": 0,
                "last_call_ts": 0.0,
                "last_error_ts": 0.0,
                "cache": {},
            }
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
        st.setdefault("last_error_ts", 0.0)
        st.setdefault("cache", {})
        return st

    def _save_state(self, state: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.state_path)), exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.state_path)

    @staticmethod
    def _make_cache_key(
        industry: Optional[str], compact_data: Dict[str, Any], discord_format: bool = False
    ) -> str:
        promoted = compact_data.get("stage1", {}).get("promoted_codes", [])
        latest_periods = {
            t.get("code"): (t.get("quality_summary") or {}).get("latest_period")
            for t in (compact_data.get("stage2") or {}).get("targets", [])
        }
        payload_sig = json.dumps(
            {
                "industry": industry or "",
                "promoted": promoted,
                "latest_periods": latest_periods,
                "discord_format": discord_format,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(payload_sig.encode("utf-8")).hexdigest()[:24]

    @staticmethod
    def _find_usable_cache(
        state: Dict[str, Any],
        cache_key: str,
        industry: Optional[str],
        discord_format: bool,
        now_ts: float,
        cache_hours: float,
    ) -> Optional[Dict[str, Any]]:
        cache_map = state.get("cache") or {}
        candidates = []
        if cache_key in cache_map:
            candidates.append(cache_map[cache_key])
        # Fallback: match same (industry, discord_format) even if promoted set slightly shifted
        ind_norm = industry or ""
        for entry in sorted(cache_map.values(), key=lambda e: e.get("ts", 0), reverse=True):
            if entry.get("industry", "") == ind_norm and bool(entry.get("discord_format", False)) == bool(discord_format):
                candidates.append(entry)
                break
        for entry in candidates:
            age_hours = (now_ts - float(entry.get("ts", 0))) / 3600.0
            if (cache_hours <= 0 or age_hours < cache_hours) and entry.get("text"):
                return entry
        return None

    def analyze(
        self,
        pipeline: Dict[str, Any],
        industry: Optional[str] = None,
        use_cache: bool = True,
        discord_format: bool = False,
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
        cache_key = self._make_cache_key(industry, compact, discord_format=discord_format)
        prompt_text = load_standard_prompt(industry=industry, prompt_path=self.prompt_path)
        format_note = ""
        if discord_format:
            format_note = (
                "\n\n### 【Discord Embed 排版規範（務必遵守）】\n"
                "- 此次輸出將嵌入 Discord Embed（系統已另外附上一階 10 檔量化總表，你可簡要總結一階結果後，把篇幅重點放在【二階深度體檢】與【最終決策排序】）。\n"
                "- 總字數請控制在 **3200 字以內**，條理分明、避免冗長重複。\n"
                "- **請勿使用 `####` 四級以上標題**、**請勿使用 `---` 分隔線**；請使用 `###` 標題、`**粗體**`、`` `數字` `` 與 `•` 條列。\n"
                "- 最終投資決策排序請輸出精簡的 Markdown 表格（欄位控制在 4~5 欄、每格精簡），系統會自動轉成等寬程式碼區塊表格。\n"
            )
        full_input = (
            f"{prompt_text}{format_note}\n\n"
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
                        "model": entry.get("model", self.model),
                        "cached": True,
                        "error": None,
                        "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                    }

            # 2. Daily quota protection (still serve usable cache if available)
            if state["count"] >= self.daily_limit:
                msg = f"已達今日 LLM 呼叫上限 ({state['count']}/{self.daily_limit})，請明日再試或調整 GEMINI_DAILY_LIMIT。"
                fallback = self._find_usable_cache(
                    state, cache_key, industry, discord_format, now_ts, self.cache_hours
                )
                if fallback:
                    return {
                        "ok": True,
                        "text": fallback["text"],
                        "model": fallback.get("model", self.model),
                        "cached": True,
                        "fallback_note": "已達今日額度上限，顯示最近快取報告",
                        "error": None,
                        "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                    }
                return {
                    "ok": False,
                    "text": "",
                    "cached": False,
                    "error": msg,
                    "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                }

            # 3. Cooldown protection (still serve usable cache if available)
            elapsed = now_ts - float(state.get("last_call_ts", 0.0))
            if state["last_call_ts"] > 0 and elapsed < self.min_interval_sec:
                wait_sec = int(self.min_interval_sec - elapsed)
                fallback = self._find_usable_cache(
                    state, cache_key, industry, discord_format, now_ts, self.cache_hours
                )
                if fallback:
                    return {
                        "ok": True,
                        "text": fallback["text"],
                        "model": fallback.get("model", self.model),
                        "cached": True,
                        "fallback_note": f"冷卻保護中（剩 {wait_sec}s），顯示最近快取報告",
                        "error": None,
                        "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                    }
                return {
                    "ok": False,
                    "text": "",
                    "cached": False,
                    "error": f"API 冷卻保護中，請於 {wait_sec} 秒後再試（避免過度呼叫）。",
                    "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                }

            err_elapsed = now_ts - float(state.get("last_error_ts", 0.0))
            if state["last_error_ts"] > 0 and err_elapsed < self.error_cooldown_sec:
                wait_sec = int(self.error_cooldown_sec - err_elapsed)
                return {
                    "ok": False,
                    "text": "",
                    "cached": False,
                    "error": f"上游 API 剛發生暫時性異常，請於 {wait_sec} 秒後再試。",
                    "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                }

            models_to_try = [self.model] + self.fallback_models[:2]
            body = {
                "contents": [{"parts": [{"text": full_input}]}],
                "generationConfig": {
                    "temperature": 0.2,
                    "maxOutputTokens": 4096,
                },
            }

            used_model = self.model
            text = ""
            last_error = "Gemini API 回應異常"

            for idx, candidate_model in enumerate(models_to_try):
                used_model = candidate_model
                url = _GEMINI_API_URL.format(model=candidate_model)
                resp = requests.post(
                    url,
                    headers={
                        "x-goog-api-key": self.api_key,
                        "Content-Type": "application/json",
                    },
                    json=body,
                    timeout=60,
                )
                if resp.ok:
                    data = resp.json()
                    candidates = data.get("candidates") or []
                    parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
                    text = "".join(p.get("text", "") for p in parts).strip()
                    if text:
                        break
                    last_error = f"{candidate_model} 回傳內容為空"
                    continue

                err_msg = ""
                try:
                    err_msg = (resp.json().get("error") or {}).get("message", "")
                except Exception:
                    err_msg = resp.text[:150]
                logger.warning("Gemini API error (%s, model=%s): %s", resp.status_code, candidate_model, err_msg[:200])
                print(f"Gemini API error ({resp.status_code}, model={candidate_model}): {err_msg[:200]}")
                last_error = f"Gemini API ({candidate_model}) HTTP {resp.status_code}: {err_msg[:120]}"

                # Fall back on transient overload / rate limit (503 / 429) or deprecated model (404)
                if resp.status_code not in (404, 429, 503) or idx == len(models_to_try) - 1:
                    break

            if not text:
                state["last_error_ts"] = time.time()
                self._save_state(state)
                return {
                    "ok": False,
                    "text": "",
                    "cached": False,
                    "error": last_error,
                    "usage": {"daily_count": state["count"], "daily_limit": self.daily_limit},
                }

            # Record successful call & cache
            state["count"] += 1
            state["last_call_ts"] = time.time()
            cache_map = state["cache"]
            cache_map[cache_key] = {
                "ts": state["last_call_ts"],
                "text": text,
                "model": used_model,
                "industry": industry or "",
                "discord_format": discord_format,
            }
            if len(cache_map) > 10:
                oldest_keys = sorted(cache_map.keys(), key=lambda k: cache_map[k].get("ts", 0))[:-10]
                for k in oldest_keys:
                    cache_map.pop(k, None)
            self._save_state(state)

            return {
                "ok": True,
                "text": text,
                "model": used_model,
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
