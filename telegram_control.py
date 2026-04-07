import json
import os
import threading
import time
from datetime import datetime

import requests

from notifier import send_message


_CONTROL_FILE_LOCK = threading.RLock()

_VALID_STATUSES = {
    "IDLE",
    "PAUSED",
    "CONFIRM_PENDING",
    "EMERGENCY_PENDING",
    "EMERGENCY_EXECUTING",
    "EMERGENCY_DONE",
}


DEFAULT_CONTROL_STATE = {
    "version": 1,
    "updated_seq": 0,
    "status": "IDLE",
    "paused": False,
    "stop_now_requested": False,
    "emergency_stop_confirmed": False,
    "emergency_stop_executing": False,
    "pending_confirm": "",
    "confirm_requested_at": "",
    "confirm_expires_at": "",
    "emergency_retry_count": 0,
    "emergency_first_requested_at": "",
    "last_waiting_alert_key": "",
    "last_waiting_alert_at": "",
    "last_critical_alert_key": "",
    "last_critical_alert_at": "",
    "last_emergency_action_at": "",
    "last_command": "",
    "last_command_at": "",
    "updated_at": "",
    "updated_by": "",
}


def _now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _to_float(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return float(default)


def _parse_ts(time_text: str) -> float:
    if not time_text or not isinstance(time_text, str):
        return 0.0
    try:
        dt = datetime.strptime(time_text.strip(), "%Y-%m-%d %H:%M:%S")
        return dt.timestamp()
    except Exception:
        return 0.0


def _ensure_parent_dir(path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)


def _atomic_write_json(path: str, payload: dict) -> None:
    _ensure_parent_dir(path)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def normalize_control_state(state: dict) -> dict:
    merged = dict(DEFAULT_CONTROL_STATE)
    if isinstance(state, dict):
        merged.update(state)

    status = str(merged.get("status", "IDLE") or "IDLE").upper()
    if status not in _VALID_STATUSES:
        status = "IDLE"
    merged["status"] = status

    try:
        merged["version"] = int(merged.get("version", 1) or 1)
    except Exception:
        merged["version"] = 1
    if merged["version"] <= 0:
        merged["version"] = 1

    try:
        merged["updated_seq"] = int(merged.get("updated_seq", 0) or 0)
    except Exception:
        merged["updated_seq"] = 0
    if merged["updated_seq"] < 0:
        merged["updated_seq"] = 0

    # status-based bool compatibility
    if status == "IDLE":
        merged["paused"] = False
        merged["stop_now_requested"] = False
        merged["emergency_stop_confirmed"] = False
        merged["emergency_stop_executing"] = False
    elif status == "PAUSED":
        merged["paused"] = True
        merged["stop_now_requested"] = False
        merged["emergency_stop_confirmed"] = False
        merged["emergency_stop_executing"] = False
    elif status == "CONFIRM_PENDING":
        merged["paused"] = True
        merged["stop_now_requested"] = False
        merged["emergency_stop_confirmed"] = False
        merged["emergency_stop_executing"] = False
    elif status == "EMERGENCY_PENDING":
        merged["paused"] = True
        merged["stop_now_requested"] = True
        merged["emergency_stop_confirmed"] = True
        merged["emergency_stop_executing"] = False
    elif status == "EMERGENCY_EXECUTING":
        merged["paused"] = True
        merged["stop_now_requested"] = True
        merged["emergency_stop_confirmed"] = True
        merged["emergency_stop_executing"] = True
    elif status == "EMERGENCY_DONE":
        merged["paused"] = True
        merged["stop_now_requested"] = False
        merged["emergency_stop_confirmed"] = False
        merged["emergency_stop_executing"] = False

    if not merged.get("updated_at"):
        merged["updated_at"] = _now_str()
    if not merged.get("last_command_at"):
        merged["last_command_at"] = merged.get("updated_at")

    return merged


def _load_control_state_unlocked(path: str):
    if not path:
        return normalize_control_state({}), False
    if not os.path.exists(path):
        return normalize_control_state({}), True
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return normalize_control_state({}), True
        return normalize_control_state(data), False
    except Exception:
        return normalize_control_state({}), True


def load_control_state(path: str) -> dict:
    with _CONTROL_FILE_LOCK:
        state, recovered = _load_control_state_unlocked(path)
        if recovered and path:
            try:
                _atomic_write_json(path, state)
            except Exception as e:
                print(f"[TELEGRAM_CONTROL] load recovery failed: {e}")
        return state


def save_control_state(state: dict, path: str) -> None:
    if not path:
        return
    with _CONTROL_FILE_LOCK:
        payload = normalize_control_state(state if isinstance(state, dict) else {})
        payload["updated_seq"] = int(payload.get("updated_seq", 0) or 0) + 1
        payload["updated_at"] = _now_str()
        payload["last_command_at"] = payload.get("last_command_at") or payload["updated_at"]
        _atomic_write_json(path, payload)


def update_control_state(path: str, mutator) -> dict:
    with _CONTROL_FILE_LOCK:
        state, _ = _load_control_state_unlocked(path)
        working = normalize_control_state(dict(state))
        try:
            mutated = mutator(working)
        except Exception:
            mutated = working
        final_state = normalize_control_state(mutated if isinstance(mutated, dict) else working)
        final_state["updated_seq"] = int(working.get("updated_seq", 0) or 0) + 1
        final_state["updated_at"] = _now_str()
        final_state["last_command_at"] = final_state.get("last_command_at") or final_state["updated_at"]
        _atomic_write_json(path, final_state)
        return final_state


def reset_pending_confirm(state: dict) -> dict:
    updated = normalize_control_state(state)
    updated["pending_confirm"] = ""
    updated["confirm_requested_at"] = ""
    updated["confirm_expires_at"] = ""
    return updated


def _set_status(state: dict, status: str, updated_by: str, last_command: str = "") -> dict:
    s = normalize_control_state(state)
    s["status"] = str(status or "IDLE").upper()
    s = normalize_control_state(s)
    s["updated_by"] = updated_by
    if last_command:
        s["last_command"] = last_command
        s["last_command_at"] = _now_str()
    return s


def set_status_idle(path, updated_by="telegram"):
    def _mut(state):
        s = _set_status(state, "IDLE", updated_by, "/resume")
        s = reset_pending_confirm(s)
        s["emergency_retry_count"] = 0
        s["emergency_first_requested_at"] = ""
        s["last_waiting_alert_key"] = ""
        s["last_waiting_alert_at"] = ""
        s["last_critical_alert_key"] = ""
        s["last_critical_alert_at"] = ""
        return s

    return update_control_state(path, _mut)


def set_status_paused(path, updated_by="telegram"):
    def _mut(state):
        s = _set_status(state, "PAUSED", updated_by, "/pause")
        s = reset_pending_confirm(s)
        s["emergency_retry_count"] = 0
        s["emergency_first_requested_at"] = ""
        s["last_waiting_alert_key"] = ""
        s["last_waiting_alert_at"] = ""
        s["last_critical_alert_key"] = ""
        s["last_critical_alert_at"] = ""
        return s

    return update_control_state(path, _mut)


def request_stop_confirmation(path, timeout_seconds, updated_by="telegram"):
    now_ts = time.time()
    expires_ts = now_ts + max(1, int(timeout_seconds or 60))

    def _mut(state):
        s = _set_status(state, "CONFIRM_PENDING", updated_by, "/stop_now")
        s["pending_confirm"] = "stop_now"
        s["confirm_requested_at"] = datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M:%S")
        s["confirm_expires_at"] = datetime.fromtimestamp(expires_ts).strftime("%Y-%m-%d %H:%M:%S")
        if not s.get("emergency_first_requested_at"):
            s["emergency_first_requested_at"] = datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M:%S")
        s["emergency_retry_count"] = 0
        s["last_waiting_alert_key"] = ""
        s["last_waiting_alert_at"] = ""
        s["last_critical_alert_key"] = ""
        s["last_critical_alert_at"] = ""
        return s

    return update_control_state(path, _mut)


def confirm_emergency_stop(path, now_ts, updated_by="telegram"):
    result = {"confirmed": False, "message": ""}

    def _mut(state):
        s = normalize_control_state(state)
        if str(s.get("status") or "").upper() != "CONFIRM_PENDING":
            result["message"] = "확인 대기중인 /stop_now 요청이 없습니다."
            return s
        if str(s.get("pending_confirm") or "").strip().lower() != "stop_now":
            result["message"] = "확인 대기중인 /stop_now 요청이 없습니다."
            return s
        expires_ts = _parse_ts(s.get("confirm_expires_at", ""))
        if expires_ts <= 0:
            result["message"] = "확인 만료 시간을 확인할 수 없어 요청을 취소했습니다."
            return s
        if float(now_ts) > expires_ts:
            result["message"] = "확인 시간이 만료되어 /stop_now 요청을 취소했습니다."
            return s

        s = _set_status(s, "EMERGENCY_PENDING", updated_by, "/confirm_stop")
        s = reset_pending_confirm(s)
        s["emergency_retry_count"] = 0
        if not s.get("emergency_first_requested_at"):
            s["emergency_first_requested_at"] = _now_str()
        s["last_waiting_alert_key"] = ""
        s["last_waiting_alert_at"] = ""
        s["last_critical_alert_key"] = ""
        s["last_critical_alert_at"] = ""
        result["confirmed"] = True
        result["message"] = "긴급청산이 예약되었고 곧 실행됩니다. 신규 매수는 중지됩니다."
        return s

    state = update_control_state(path, _mut)
    return state, bool(result["confirmed"]), str(result["message"])


def begin_emergency_execution(path, updated_by="main"):
    def _mut(state):
        s = normalize_control_state(state)
        s = _set_status(s, "EMERGENCY_EXECUTING", updated_by, "emergency_stop_executing")
        s["last_emergency_action_at"] = _now_str()
        return s

    return update_control_state(path, _mut)


def finish_emergency_execution(path, updated_by="main"):
    def _mut(state):
        s = normalize_control_state(state)
        s = _set_status(s, "EMERGENCY_DONE", updated_by, "emergency_stop_done")
        s = reset_pending_confirm(s)
        s["emergency_retry_count"] = 0
        s["last_waiting_alert_key"] = ""
        s["last_waiting_alert_at"] = ""
        s["last_critical_alert_key"] = ""
        s["last_critical_alert_at"] = ""
        s["last_emergency_action_at"] = _now_str()
        return s

    return update_control_state(path, _mut)


def mark_emergency_waiting(path, now_text, increment_retry: bool):
    def _mut(state):
        s = normalize_control_state(state)
        if str(s.get("status") or "").upper() not in {"EMERGENCY_PENDING", "EMERGENCY_EXECUTING"}:
            s = _set_status(s, "EMERGENCY_PENDING", "main", "emergency_waiting")
        if not s.get("emergency_first_requested_at"):
            s["emergency_first_requested_at"] = now_text or _now_str()
        if increment_retry:
            s["emergency_retry_count"] = int(s.get("emergency_retry_count", 0) or 0) + 1
        s["last_emergency_action_at"] = now_text or _now_str()
        return s

    return update_control_state(path, _mut)


def reset_emergency_retry(path, updated_by="main"):
    def _mut(state):
        s = normalize_control_state(state)
        s["emergency_retry_count"] = 0
        s["emergency_first_requested_at"] = ""
        s["updated_by"] = updated_by
        return s

    return update_control_state(path, _mut)


def expire_pending_confirmation_if_needed(path: str, now_ts: float) -> dict:
    def _mut(state):
        s = normalize_control_state(state)
        if str(s.get("status") or "").upper() != "CONFIRM_PENDING":
            return s
        if str(s.get("pending_confirm") or "").strip().lower() != "stop_now":
            return s
        expires_ts = _parse_ts(s.get("confirm_expires_at", ""))
        if expires_ts > 0 and float(now_ts) > expires_ts:
            s = _set_status(s, "PAUSED", "system", "confirm_expired")
            s = reset_pending_confirm(s)
        return s

    return update_control_state(path, _mut)


def should_send_rate_limited_alert(path: str, key: str, now_text: str, window_seconds: int, bucket: str = "waiting") -> bool:
    result = {"send": False}

    def _mut(state):
        s = normalize_control_state(state)
        bucket_name = "waiting" if str(bucket).lower() != "critical" else "critical"
        key_field = "last_waiting_alert_key" if bucket_name == "waiting" else "last_critical_alert_key"
        at_field = "last_waiting_alert_at" if bucket_name == "waiting" else "last_critical_alert_at"

        prev_key = str(s.get(key_field) or "")
        prev_at = str(s.get(at_field) or "")
        prev_ts = _parse_ts(prev_at)
        now_ts_local = _parse_ts(now_text) if now_text else time.time()
        if now_ts_local <= 0:
            now_ts_local = time.time()

        same_key = prev_key == str(key or "")
        within_window = False
        if prev_ts > 0:
            within_window = (now_ts_local - prev_ts) < max(0, int(window_seconds or 0))

        if same_key and within_window:
            result["send"] = False
            return s

        s[key_field] = str(key or "")
        s[at_field] = now_text or _now_str()
        result["send"] = True
        return s

    update_control_state(path, _mut)
    return bool(result["send"])


def save_runtime_status(path: str, payload: dict) -> None:
    if not path:
        return
    data = payload if isinstance(payload, dict) else {}
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def load_runtime_status(path: str) -> dict:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def build_status_message(control_state: dict, runtime_status: dict) -> str:
    control = normalize_control_state(control_state if isinstance(control_state, dict) else {})
    runtime = runtime_status if isinstance(runtime_status, dict) else {}

    mode = runtime.get("mode", "UNKNOWN")
    available_cash = runtime.get("available_cash_krw", 0.0)
    markets = runtime.get("markets", {}) if isinstance(runtime.get("markets", {}), dict) else {}
    eth = markets.get("KRW-ETH", {}) if isinstance(markets.get("KRW-ETH", {}), dict) else {}

    lines = [
        "[BOT STATUS]",
        f"status={control.get('status')}",
        f"paused={control.get('paused')}",
        f"pending_confirm={control.get('pending_confirm') or '-'}",
        f"confirm_expires_at={control.get('confirm_expires_at') or '-'}",
        f"emergency_retry_count={control.get('emergency_retry_count', 0)}",
        f"mode={mode}",
        f"eth_has_position={eth.get('has_position', False)}",
        f"eth_entry_price={eth.get('actual_entry_price', eth.get('entry_price', '-'))}",
        f"eth_remaining_qty={eth.get('remaining_qty', '-')}",
        f"available_cash_krw={available_cash}",
        f"updated_at={control.get('updated_at')}",
    ]
    return "\n".join(lines)


def _reply(text: str):
    try:
        send_message(text)
    except Exception as e:
        print(f"[TELEGRAM_CONTROL] reply failed: {e}")


def poll_telegram_commands_forever(
    bot_token: str,
    chat_id: str,
    control_file: str,
    runtime_status_file: str,
    poll_interval: int = 2,
    confirm_timeout_seconds: int = 60,
):
    if not bot_token or not chat_id:
        return

    base_url = f"https://api.telegram.org/bot{bot_token}"
    allowed_chat_id = str(chat_id)
    offset = None

    load_control_state(control_file)

    try:
        warmup_resp = requests.get(f"{base_url}/getUpdates", params={"timeout": 0}, timeout=10)
        data = warmup_resp.json() if warmup_resp.status_code == 200 else {}
        updates = data.get("result", []) if isinstance(data, dict) else []
        if updates:
            offset = int(updates[-1].get("update_id", 0)) + 1
    except Exception as e:
        print(f"[TELEGRAM_CONTROL] warmup failed: {e}")

    while True:
        try:
            params = {"timeout": 25}
            if offset is not None:
                params["offset"] = offset

            resp = requests.get(f"{base_url}/getUpdates", params=params, timeout=35)
            if resp.status_code != 200:
                time.sleep(max(1, int(poll_interval or 2)))
                continue

            body = resp.json() if resp.text else {}
            updates = body.get("result", []) if isinstance(body, dict) else []

            for upd in updates:
                try:
                    update_id = int(upd.get("update_id", 0))
                    offset = update_id + 1

                    msg = upd.get("message") or upd.get("edited_message") or {}
                    text = str(msg.get("text") or "").strip()
                    from_chat = str((msg.get("chat") or {}).get("id") or "")

                    if not text.startswith("/"):
                        continue
                    if from_chat != allowed_chat_id:
                        continue

                    cmd = text.split()[0].strip().lower()

                    if cmd == "/pause":
                        set_status_paused(control_file, updated_by="telegram")
                        _reply("신규 매수를 일시중지했습니다. 기존 포지션 관리는 계속됩니다.")

                    elif cmd == "/resume":
                        state = load_control_state(control_file)
                        status = str((state or {}).get("status") or "IDLE").upper()
                        if status in {"CONFIRM_PENDING", "EMERGENCY_PENDING", "EMERGENCY_EXECUTING"}:
                            _reply("resume blocked because emergency flow is active")
                        elif status in {"PAUSED", "EMERGENCY_DONE"}:
                            set_status_idle(control_file, updated_by="telegram")
                            _reply("일시중지를 해제했습니다. 신규 매수를 다시 허용합니다.")
                        else:
                            _reply("현재는 이미 운영 상태입니다.")

                    elif cmd == "/status":
                        state = load_control_state(control_file)
                        runtime_status = load_runtime_status(runtime_status_file)
                        _reply(build_status_message(state, runtime_status))

                    elif cmd == "/stop_now":
                        request_stop_confirmation(control_file, confirm_timeout_seconds, updated_by="telegram")
                        _reply(
                            "긴급정지 확인 대기 상태입니다.\n"
                            f"{int(confirm_timeout_seconds)}초 안에 /confirm_stop 을 보내면 즉시 청산합니다."
                        )

                    elif cmd == "/confirm_stop":
                        _, _, message = confirm_emergency_stop(control_file, time.time(), updated_by="telegram")
                        _reply(message)

                    else:
                        _reply("지원 명령: /pause /resume /status /stop_now /confirm_stop")

                except Exception as cmd_e:
                    print(f"[TELEGRAM_CONTROL] command handling failed: {cmd_e}")

        except Exception as e:
            print(f"[TELEGRAM_CONTROL] polling error: {e}")
            time.sleep(max(1, int(poll_interval or 2)))


def start_control_listener(
    bot_token: str,
    chat_id: str,
    control_file: str,
    runtime_status_file: str,
    poll_interval: int = 2,
    confirm_timeout_seconds: int = 60,
):
    th = threading.Thread(
        target=poll_telegram_commands_forever,
        kwargs={
            "bot_token": bot_token,
            "chat_id": chat_id,
            "control_file": control_file,
            "runtime_status_file": runtime_status_file,
            "poll_interval": poll_interval,
            "confirm_timeout_seconds": confirm_timeout_seconds,
        },
        daemon=True,
    )
    th.start()
    return th
