"""Pluggable decision engine for Google Meet assistant (lobby checks & caption wake-up)."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import typesafe_sdk as ts

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "meet_config.json"
DEFAULT_MEETING_URL = ""
DEFAULT_MEETING_URLS: list[str] = []
DEFAULT_ASSISTANT_NAME = "小助手"

_MEET_CODE_RE = re.compile(r"^[a-z]{3}-[a-z]{4}-[a-z]{3}$", re.I)
_MEET_URL_RE = re.compile(
    r"^https?://meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})(?:[/?#].*)?$",
    re.I,
)


def _discover_vault_key_paths() -> list[Path]:
    paths: list[Path] = []
    cfg_paths = (read_config().get("decision_engine") or {}).get("vault_key_paths") or []
    for raw in cfg_paths:
        s = str(raw or "").strip()
        if s:
            paths.append(Path(s))
    env_file = os.environ.get("TYPESAFE_API_KEY_FILE", "").strip()
    if env_file:
        paths.append(Path(env_file))
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        vault_root = Path(appdata) / "OpenBot" / "agent-api-keys" / ".vault"
        if vault_root.is_dir():
            paths.extend(sorted(vault_root.glob("*/TYPESAFE_API_KEY")))
    return paths


VAULT_KEY_PATHS: list[Path] = []

ZERO_PARTICIPANT_RE = re.compile(
    r"目前沒有其他參與者|沒有其他參與者|没有其他参与者|尚未有任何人加入|尚未有人加入|"
    r"no one else is here|no one is in this call|no other participants",
    re.I,
)
LOADING_RE = re.compile(
    r"正在尋找這場通話的其他參與者|正在寻找这场通话的其他参与者|getting ready|looking for others|joining\.\.\.",
    re.I,
)
# Named + N others (Traditional/Simplified Chinese & English)
ZH_NAMED_OTHERS_RE = re.compile(
    r"^(.+?)\s*(?:和|與|以及|及)\s*(?:其他|另外|另|其餘|其余)\s*(\d+)\s*(?:人|位).*?(?:正在通話中|在通話中|正在參與通話|正在通话中|在通话中|已加入這場通話|已加入這場視訊通話|已加入通話|已加入这场通话|已加入这场视频通话)$"
)
EN_NAMED_OTHERS_RE = re.compile(
    r"^(.+?)\s*,?\s*and\s+(\d+)\s+(?:other|others|more)\s+(?:people\s+)?(?:(?:are\s+)?in\s+this\s+call|(?:have\s+)?joined\s+this\s+call)\.?$",
    re.I,
)
# Pure numeric count
ZH_COUNT_ONLY_RE = re.compile(
    r"^(?:目前)?(?:有\s*)?(\d+)\s*(?:人|位參與者|位参与者|位).*?(?:正在通話中|在通話中|正在參與通話|正在通话中|在通话中|已加入這場通話|已加入這場視訊通話|已加入通話|已加入这场通话|已加入这场视频通话)$"
)
EN_COUNT_ONLY_RE = re.compile(
    r"^(?:there\s+are\s+)?(\d+)\s+(?:people|participants?)\s+(?:(?:are\s+)?in\s+this\s+call|(?:have\s+)?joined\s+this\s+call)\.?$",
    re.I,
)
# Named 1..N without "others"
ZH_NAMED_ONLY_RE = re.compile(
    r"^(.+?)\s*(?:正在通話中|在通話中|正在參與通話|正在通话中|在通话中|已加入這場通話|已加入這場視訊通話|已加入通話|已加入这场通话|已加入这场视频通话)$"
)
EN_NAMED_ONLY_RE = re.compile(
    r"^(.+?)\s+(?:(?:is|are)\s+in\s+this\s+call|(?:has|have)\s+joined\s+this\s+call)\.?$",
    re.I,
)


def read_config() -> dict[str, Any]:
    """Read meet_config.json dynamically so config changes apply without a restart."""
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def normalize_meeting_url(raw: str | None) -> str | None:
    """Normalize a Google Meet link or xxx-yyyy-zzz code to https://meet.google.com/xxx-yyyy-zzz."""
    s = str(raw or "").strip()
    if not s:
        return None
    m = _MEET_URL_RE.match(s)
    if m:
        return f"https://meet.google.com/{m.group(1).lower()}"
    if _MEET_CODE_RE.match(s):
        return f"https://meet.google.com/{s.lower()}"
    return None


def meeting_code_from_url(url: str | None) -> str:
    """Extract meeting code (e.g. abc-defg-hij) from a Meet URL or raw code."""
    s = str(url or "").strip()
    if not s:
        return "unknown"
    m = _MEET_URL_RE.match(s)
    if m:
        return m.group(1).lower()
    tail = s.rstrip("/").split("/")[-1].split("?")[0].strip().lower()
    return tail or "unknown"


def get_meeting_urls() -> list[str]:
    """Return configured priority list of Google Meet URLs (deduplicated)."""
    cfg = read_config()
    raw_list = cfg.get("meeting_urls")
    urls: list[str] = []
    if isinstance(raw_list, list):
        for item in raw_list:
            s = str(item or "").strip()
            if not s:
                continue
            norm = normalize_meeting_url(s)
            val = norm or s
            if val not in urls:
                urls.append(val)
    if not urls:
        single = str(cfg.get("meeting_url") or "").strip()
        if single:
            urls.append(normalize_meeting_url(single) or single)
    return urls or list(DEFAULT_MEETING_URLS)


def get_meeting_url() -> str:
    cfg = read_config()
    single = str(cfg.get("meeting_url") or "").strip()
    if single:
        return normalize_meeting_url(single) or single
    urls = get_meeting_urls()
    return urls[0] if urls else ""


def set_active_meeting_url(url: str) -> bool:
    """Persist the currently active meeting_url into meet_config.json (UTF-8 without BOM)."""
    target = normalize_meeting_url(url) or str(url or "").strip()
    if not target:
        return False
    cfg = read_config()
    if not isinstance(cfg, dict):
        cfg = {}
    if str(cfg.get("meeting_url") or "").strip() == target:
        return True
    cfg["meeting_url"] = target
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)
    return True


def get_assistant_name() -> str:
    return str(read_config().get("assistant_name") or "").strip() or DEFAULT_ASSISTANT_NAME


def get_assistant_names() -> list[str]:
    cfg = read_config()
    names = [str(cfg.get("assistant_name") or "").strip() or DEFAULT_ASSISTANT_NAME]
    aliases = cfg.get("assistant_aliases") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    for item in aliases:
        s = str(item).strip()
        if s and s not in names:
            names.append(s)
    return names


def get_decision_config() -> dict[str, Any]:
    cfg = read_config().get("decision_engine")
    de = dict(cfg) if isinstance(cfg, dict) else {}
    return {
        "caption_wake_backend": str(de.get("caption_wake_backend") or "jev").strip().lower(),
        "lobby_check_backend": str(de.get("lobby_check_backend") or "programmatic_with_fallback").strip().lower(),
        "fallback_backend": str(de.get("fallback_backend") or "jev").strip().lower(),
        "jev_model": str(de.get("jev_model") or "jev-1.13.0").strip(),
        "jev_timeout_s": float(de.get("jev_timeout_s") or 8.0),
        "high_confidence_noul_threshold": float(
            0.85 if de.get("high_confidence_noul_threshold") is None else de.get("high_confidence_noul_threshold")
        ),
        "openai_compatible": dict(de.get("openai_compatible") or {}),
    }


def _read_env_or_registry(var_name: str) -> str:
    val = os.environ.get(var_name, "").strip()
    if val:
        return val
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            reg_val, _ = winreg.QueryValueEx(k, var_name)
            return str(reg_val).strip()
    except OSError:
        return ""


def load_typesafe_key() -> str:
    env_val = _read_env_or_registry("TYPESAFE_API_KEY")
    if env_val:
        return env_val
    for p in (VAULT_KEY_PATHS or _discover_vault_key_paths()):
        if p.is_file():
            try:
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val
            except OSError:
                continue
    return ""


def _split_names(raw: str) -> list[str]:
    """Split participant name lists carefully without breaking 3-char Chinese names containing '和'."""
    text = raw.strip(" \t\r\n,，、")
    if not text:
        return []
    # First split on explicit punctuation or spaced English/Chinese conjunctions
    parts = re.split(r"\s*[、,，]\s*|\s+(?:and|和|與|以及|及)\s+", text, flags=re.I)
    out: list[str] = []
    for part in parts:
        part = re.sub(r"^(?:and|和|與|以及|及)\s+", "", part.strip(), flags=re.I).strip()
        if not part:
            continue
        # Handle unspaced Chinese conjunctions like '王小明和林小華' or '王小明和LAB USER' when both sides are >=2 chars
        sub = re.match(r"^([^和與]{2,}?)(?:和|與)([^和與]{2,})$", part)
        if sub and len(sub.group(1).strip()) >= 2 and len(sub.group(2).strip()) >= 2:
            out.extend([sub.group(1).strip(), sub.group(2).strip()])
        else:
            out.append(part)
    return [x for x in out if x]


def _is_assistant_name(name: str, assistant_names: list[str]) -> bool:
    nl = name.strip().lower()
    if not nl:
        return False
    for a in assistant_names:
        al = a.strip().lower()
        if not al:
            continue
        if nl == al or al in nl:
            return True
    return False


def parse_lobby_participants_programmatic(
    lobby_text: str,
    avatar_count: int = 0,
    assistant_names: list[str] | None = None,
) -> dict[str, Any]:
    """Parse Google Meet pre-join lobby text without calling any external model."""
    assist_list = list(assistant_names or get_assistant_names())
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (lobby_text or "").splitlines()]
    lines = [ln for ln in lines if ln]
    joined = "\n".join(lines)

    for ln in lines:
        if ZERO_PARTICIPANT_RE.search(ln):
            return {
                "recognized": True,
                "total_count": 0,
                "human_count": 0,
                "named": [],
                "matched_line": ln,
                "reason": "zero_participants",
                "source": "programmatic",
            }

    for ln in lines:
        if m := ZH_NAMED_OTHERS_RE.match(ln):
            named = _split_names(m.group(1))
            others = int(m.group(2))
            human_named = [n for n in named if not _is_assistant_name(n, assist_list)]
            total = len(named) + others
            humans = len(human_named) + others
            return {
                "recognized": True,
                "total_count": total,
                "human_count": humans,
                "named": named,
                "matched_line": ln,
                "reason": "zh_named_others",
                "source": "programmatic",
            }
        if m := EN_NAMED_OTHERS_RE.match(ln):
            named = _split_names(m.group(1))
            others = int(m.group(2))
            human_named = [n for n in named if not _is_assistant_name(n, assist_list)]
            total = len(named) + others
            humans = len(human_named) + others
            return {
                "recognized": True,
                "total_count": total,
                "human_count": humans,
                "named": named,
                "matched_line": ln,
                "reason": "en_named_others",
                "source": "programmatic",
            }
        if m := ZH_COUNT_ONLY_RE.match(ln):
            total = int(m.group(1))
            return {
                "recognized": True,
                "total_count": total,
                "human_count": total,
                "named": [],
                "matched_line": ln,
                "reason": "zh_count_only",
                "source": "programmatic",
            }
        if m := EN_COUNT_ONLY_RE.match(ln):
            total = int(m.group(1))
            return {
                "recognized": True,
                "total_count": total,
                "human_count": total,
                "named": [],
                "matched_line": ln,
                "reason": "en_count_only",
                "source": "programmatic",
            }
        if m := ZH_NAMED_ONLY_RE.match(ln):
            named = _split_names(m.group(1))
            human_named = [n for n in named if not _is_assistant_name(n, assist_list)]
            return {
                "recognized": True,
                "total_count": len(named),
                "human_count": len(human_named),
                "named": named,
                "matched_line": ln,
                "reason": "zh_named_only",
                "source": "programmatic",
            }
        if m := EN_NAMED_ONLY_RE.match(ln):
            named = _split_names(m.group(1))
            human_named = [n for n in named if not _is_assistant_name(n, assist_list)]
            return {
                "recognized": True,
                "total_count": len(named),
                "human_count": len(human_named),
                "named": named,
                "matched_line": ln,
                "reason": "en_named_only",
                "source": "programmatic",
            }

    if LOADING_RE.search(joined):
        return {
            "recognized": False,
            "total_count": None,
            "human_count": None,
            "named": [],
            "matched_line": "",
            "reason": "loading",
            "source": "programmatic",
        }

    return {
        "recognized": False,
        "total_count": None,
        "human_count": None,
        "named": [],
        "matched_line": "",
        "reason": "unrecognized_with_avatars" if avatar_count >= 2 else "unrecognized",
        "source": "programmatic",
    }


def build_jev_questions(names: list[str]) -> dict[str, Any]:
    name = names[0] if names else DEFAULT_ASSISTANT_NAME
    all_names = "、".join(names or [DEFAULT_ASSISTANT_NAME])
    return {
        "should_call_assistant": {
            "type": "noul",
            "instructions": (
                f"Should the AI meeting assistant (called {name}; also answers to {all_names}) "
                "be woken up to answer or react to this latest meeting utterance?"
            ),
            "criteria": {
                "true": (
                    f"A participant addresses the assistant by one of its names ({all_names}) either in this utterance "
                    "or in the same speaker's recent_captions from the last few seconds (e.g. calling its name first, then following up with a question or action request). "
                    "Any other nickname (for example AI) does not count."
                ),
                "false": (
                    "General discussion among other participants, small talk, or incomplete filler "
                    "where the speaker has not addressed the assistant by any of its names now or in the last few seconds."
                ),
            },
        },
        "intent": {
            "type": "choice",
            "instructions": "Classify the intent of the latest meeting utterance.",
            "criteria": {
                "direct_question_to_us": f"Addressing the assistant by one of its names ({all_names}) and asking it a question",
                "action_request": "Asking the assistant to record, check, summarize, or take an action",
                "important_decision": "Stating a key meeting decision or assigned task (note-worthy, no reply needed unless asked)",
                "general_discussion": "Normal discussion not directed at the assistant",
                "noise_or_fragment": "Incomplete fragment, filler words, or greeting not requiring action",
            },
        },
    }


class JevDecisionBackend:
    """TypeSafe JEV decision backend."""

    def __init__(self, model: str = "jev-1.13.0", timeout_s: float = 8.0) -> None:
        self.model = model
        self.timeout_s = timeout_s
        self._client: ts.TypeSafeClient | None = None
        self._client_model: str = ""

    def is_available(self) -> bool:
        return bool(load_typesafe_key())

    def _get_client(self) -> ts.TypeSafeClient | None:
        key = load_typesafe_key()
        if not key:
            return None
        os.environ["TYPESAFE_API_KEY"] = key
        if self._client is None or self._client_model != self.model:
            self._client = ts.TypeSafeClient(
                model=self.model,
                timeout=self.timeout_s,
                retry=ts.RetryPolicy(max_retries=1, timeout=self.timeout_s * 2),
            )
            self._client_model = self.model
        return self._client

    def judge_caption_wake(
        self,
        meeting_url: str,
        assistant_names: list[str],
        speaker: str,
        text: str,
        recent_captions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return {"source": "unavailable", "error": "TYPESAFE_API_KEY not configured"}
        state_payload = {
            "meeting_url": meeting_url,
            "assistant_identity": f"{assistant_names[0]} (AI meeting assistant)",
            "recent_captions": recent_captions,
            "latest_utterance": {"speaker": speaker, "text": text},
        }
        t0 = time.perf_counter()
        try:
            resp = client.system_one(state=state_payload, questions=build_jev_questions(assistant_names))
            ms = round((time.perf_counter() - t0) * 1000, 1)
            ans = {k: v.model_dump() for k, v in resp.answers.items()}
            noul_val = ans.get("should_call_assistant", {}).get("noul")
            intent_d = ans.get("intent", {})
            return {
                "source": "jev",
                "model": resp.model,
                "latency_ms": ms,
                "should_call_assistant": noul_val,
                "intent": intent_d.get("choice"),
                "intent_confidence": intent_d.get("confidence"),
                "intent_probabilities": intent_d.get("probabilities"),
            }
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "source": "error",
                "latency_ms": ms,
                "error": f"{type(exc).__name__}: {exc}",
            }

    def judge_lobby_participants(
        self,
        meeting_url: str,
        lobby_text: str,
        assistant_names: list[str],
        min_humans: int = 2,
    ) -> dict[str, Any]:
        client = self._get_client()
        if client is None:
            return {
                "recognized": False,
                "has_enough_humans": False,
                "total_count": None,
                "human_count": None,
                "source": "unavailable",
                "reason": "TYPESAFE_API_KEY not configured",
            }
        all_names = "、".join(assistant_names)
        state_payload = {
            "meeting_url": meeting_url,
            "assistant_names": assistant_names,
            "min_humans_required": min_humans,
            "lobby_text": (lobby_text or "")[:3000],
        }
        questions = {
            "has_enough_humans": {
                "type": "noul",
                "instructions": (
                    f"這段 Google Meet 大廳頁面文字是否明確顯示目前通話中已有至少 {min_humans} 位"
                    f"真人參與者（不含 AI 助理名稱 {all_names}）？"
                ),
                "criteria": {
                    "true": (
                        f"明確顯示有 {min_humans} 人以上正在通話中（例如「A 和 B 正在通話中」「A、B 和其他 1 人正在通話中」"
                        "或英文對應句式，且扣除助理名稱後仍 >= 門檻）。"
                    ),
                    "false": (
                        "顯示目前沒有其他參與者、只有 1 位真人、仍在尋找參與者、需要登入，或無法確認人數。"
                    ),
                },
            },
            "lobby_status": {
                "type": "choice",
                "instructions": "判斷目前 Google Meet 大廳頁面狀態。",
                "criteria": {
                    "enough_humans": f"通話中已有至少 {min_humans} 位真人參與者",
                    "below_threshold": "通話中只有 1 位真人參與者",
                    "zero_participants": "目前沒有其他參與者",
                    "loading_or_auth": "正在載入尋找參與者、需要登入 Google 或驗證",
                    "unknown": "頁面文字無法判讀參與者狀態",
                },
            },
        }
        t0 = time.perf_counter()
        try:
            resp = client.system_one(state=state_payload, questions=questions)
            ms = round((time.perf_counter() - t0) * 1000, 1)
            ans = {k: v.model_dump() for k, v in resp.answers.items()}
            noul_val = ans.get("has_enough_humans", {}).get("noul")
            status_d = ans.get("lobby_status", {})
            choice = status_d.get("choice")
            enough = bool((noul_val is not None and noul_val >= 0.70) or choice == "enough_humans")
            recognized = choice in {"enough_humans", "below_threshold", "zero_participants"} or (noul_val is not None)
            human_count: int | None = None
            if enough:
                human_count = min_humans
            elif choice == "zero_participants":
                human_count = 0
            elif choice == "below_threshold":
                human_count = 1
            return {
                "recognized": recognized,
                "has_enough_humans": enough,
                "total_count": None,
                "human_count": human_count,
                "source": "jev",
                "model": resp.model,
                "noul": noul_val,
                "choice": choice,
                "confidence": status_d.get("confidence"),
                "latency_ms": ms,
                "reason": f"jev:{choice}",
            }
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "recognized": False,
                "has_enough_humans": False,
                "total_count": None,
                "human_count": None,
                "source": "error",
                "latency_ms": ms,
                "reason": f"{type(exc).__name__}: {exc}",
            }


class OpenAICompatibleDecisionBackend:
    """OpenAI-compatible /chat/completions JSON decision backend for swapping out JEV."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
        self.model = str(cfg.get("model") or "").strip()
        self.api_key_env = str(cfg.get("api_key_env") or "OPENAI_API_KEY").strip()
        self.timeout_s = float(cfg.get("timeout_s") or 10.0)

    def _api_key(self) -> str:
        return _read_env_or_registry(self.api_key_env)

    def is_available(self) -> bool:
        return bool(self.base_url and self.model)

    def _chat_json(self, system_prompt: str, user_payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_available():
            raise RuntimeError("openai_compatible base_url or model not configured")
        url = f"{self.base_url}/chat/completions"
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        key = self._api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            raw = json.loads(resp.read().decode("utf-8", "replace"))
        content = raw["choices"][0]["message"]["content"]
        return json.loads(content)

    def judge_caption_wake(
        self,
        meeting_url: str,
        assistant_names: list[str],
        speaker: str,
        text: str,
        recent_captions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        sys_prompt = (
            "Return JSON only with keys: should_call_assistant (float 0..1), "
            "intent (one of direct_question_to_us, action_request, important_decision, "
            "general_discussion, noise_or_fragment), intent_confidence (float 0..1). "
            f"Only wake the assistant if one of its names ({', '.join(assistant_names)}) is addressed."
        )
        try:
            parsed = self._chat_json(
                sys_prompt,
                {
                    "meeting_url": meeting_url,
                    "assistant_names": assistant_names,
                    "recent_captions": recent_captions,
                    "latest_utterance": {"speaker": speaker, "text": text},
                },
            )
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "source": "openai_compatible",
                "model": self.model,
                "latency_ms": ms,
                "should_call_assistant": float(parsed.get("should_call_assistant", 0.0)),
                "intent": parsed.get("intent", "general_discussion"),
                "intent_confidence": float(parsed.get("intent_confidence", 0.0)),
                "intent_probabilities": None,
            }
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"source": "error", "latency_ms": ms, "error": f"{type(exc).__name__}: {exc}"}

    def judge_lobby_participants(
        self,
        meeting_url: str,
        lobby_text: str,
        assistant_names: list[str],
        min_humans: int = 2,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        sys_prompt = (
            "Extract Google Meet lobby participant count. Return JSON only with keys: "
            "recognized (bool), has_enough_humans (bool), human_count (int or null), "
            "total_count (int or null), reason (string)."
        )
        try:
            parsed = self._chat_json(
                sys_prompt,
                {
                    "meeting_url": meeting_url,
                    "assistant_names": assistant_names,
                    "min_humans_required": min_humans,
                    "lobby_text": (lobby_text or "")[:3000],
                },
            )
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "recognized": bool(parsed.get("recognized", False)),
                "has_enough_humans": bool(parsed.get("has_enough_humans", False)),
                "total_count": parsed.get("total_count"),
                "human_count": parsed.get("human_count"),
                "source": "openai_compatible",
                "model": self.model,
                "latency_ms": ms,
                "reason": str(parsed.get("reason") or "openai_compatible"),
            }
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "recognized": False,
                "has_enough_humans": False,
                "total_count": None,
                "human_count": None,
                "source": "error",
                "latency_ms": ms,
                "reason": f"{type(exc).__name__}: {exc}",
            }


class RuleOnlyCaptionBackend:
    """Zero-API keyword backend for caption wake-up."""

    def is_available(self) -> bool:
        return True

    def judge_caption_wake(
        self,
        meeting_url: str,
        assistant_names: list[str],
        speaker: str,
        text: str,
        recent_captions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        hit = any(n and n in text for n in assistant_names)
        return {
            "source": "rule_only",
            "model": "rule_only",
            "latency_ms": 0.0,
            "should_call_assistant": 0.95 if hit else 0.0,
            "intent": "direct_question_to_us" if hit else "general_discussion",
            "intent_confidence": 0.95,
            "intent_probabilities": None,
        }


_BACKEND_CACHE: dict[str, Any] = {}


def _get_backend(name: str, de_cfg: dict[str, Any]) -> Any:
    if name == "jev":
        inst = _BACKEND_CACHE.get("jev")
        if not isinstance(inst, JevDecisionBackend) or inst.model != de_cfg["jev_model"]:
            inst = JevDecisionBackend(model=de_cfg["jev_model"], timeout_s=de_cfg["jev_timeout_s"])
            _BACKEND_CACHE["jev"] = inst
        return inst
    if name == "openai_compatible":
        return OpenAICompatibleDecisionBackend(de_cfg["openai_compatible"])
    if name in {"rule_only", "programmatic"}:
        return RuleOnlyCaptionBackend()
    return JevDecisionBackend(model=de_cfg["jev_model"], timeout_s=de_cfg["jev_timeout_s"])


def is_decision_backend_available() -> bool:
    de_cfg = get_decision_config()
    return _get_backend(de_cfg["caption_wake_backend"], de_cfg).is_available()


def judge_caption_wake(
    meeting_url: str,
    assistant_names: list[str],
    speaker: str,
    text: str,
    recent_captions: list[dict[str, Any]],
) -> dict[str, Any]:
    de_cfg = get_decision_config()
    backend = _get_backend(de_cfg["caption_wake_backend"], de_cfg)
    return backend.judge_caption_wake(meeting_url, assistant_names, speaker, text, recent_captions)


def judge_lobby_participants(
    meeting_url: str,
    lobby_text: str,
    avatar_count: int = 0,
    assistant_names: list[str] | None = None,
    min_humans: int = 2,
) -> dict[str, Any]:
    de_cfg = get_decision_config()
    assist_list = list(assistant_names or get_assistant_names())
    mode = de_cfg["lobby_check_backend"]

    if mode in {"programmatic", "programmatic_with_fallback"}:
        prog = parse_lobby_participants_programmatic(
            lobby_text=lobby_text,
            avatar_count=avatar_count,
            assistant_names=assist_list,
        )
        if prog["recognized"]:
            humans = prog["human_count"] or 0
            prog["has_enough_humans"] = humans >= min_humans
            return prog
        if prog["reason"] == "loading" or mode == "programmatic":
            prog["has_enough_humans"] = False
            return prog

    fb_name = mode if mode in {"jev", "openai_compatible"} else de_cfg["fallback_backend"]
    if fb_name in {"none", "programmatic"}:
        return {
            "recognized": False,
            "has_enough_humans": False,
            "total_count": None,
            "human_count": None,
            "source": "programmatic",
            "reason": "no_fallback",
        }
    fb_backend = _get_backend(fb_name, de_cfg)
    return fb_backend.judge_lobby_participants(
        meeting_url=meeting_url,
        lobby_text=lobby_text,
        assistant_names=assist_list,
        min_humans=min_humans,
    )
