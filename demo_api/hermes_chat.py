#!/usr/bin/env python3
"""
Hermes Chat — CLI 客户端
演示 Hermes Agent API 的基础访问：
  Profile 选择 → API Key 认证 → Session 管理 → Streaming 对话

Hermes multiplex 模式下，每个 Profile 有独立的 API Key 和会话隔离。
"""

import datetime
import json
import os
import readline  # 修复中文输入退格残留问题
import sys
import time
from collections import defaultdict
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("请先安装 requests: pip install requests")

# ── 常量 ──────────────────────────────────────────────────────────
HERMES_DATA = Path.home() / ".hermes"
SCRIPT_DIR = Path(__file__).resolve().parent
CACHE_FILE = SCRIPT_DIR / ".hermes_cache.json"
BASE_URL = os.environ.get("HERMES_BASE_URL", "http://localhost:8642")
DEBUG = os.environ.get("HERMES_DEBUG", "") == "1"

# ── ANSI 颜色 ────────────────────────────────────────────────────
def _c(text, *styles):
    codes = {
        "reset": 0, "bold": 1, "dim": 2, "italic": 3,
        "red": 31, "green": 32, "yellow": 33, "blue": 34,
        "magenta": 35, "cyan": 36, "white": 37,
    }
    prefix = "".join(f"\033[{codes[s]}m" for s in styles if s in codes)
    return f"{prefix}{text}\033[0m"

# ── 缓存管理 ──────────────────────────────────────────────────────
class Cache:
    """管理 API Key 缓存和用户偏好。文件权限 600，防止泄露。"""

    def __init__(self):
        self.data = {"profiles": {}, "last_profile": None}
        self._load()

    def _load(self):
        if CACHE_FILE.exists():
            try:
                self.data = json.loads(CACHE_FILE.read_text())
            except (json.JSONDecodeError, OSError):
                pass

    def save(self):
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(self.data, indent=2, ensure_ascii=False))
        CACHE_FILE.chmod(0o600)

    # -- Profile keys --
    def get_key(self, profile):
        return self.data.get("profiles", {}).get(profile, {}).get("api_key")

    def set_key(self, profile, key):
        self.data.setdefault("profiles", {}).setdefault(profile, {})
        self.data["profiles"][profile]["api_key"] = key
        self.save()

    def clear_key(self, profile):
        p = self.data.get("profiles", {}).get(profile, {})
        p.pop("api_key", None)
        self.save()

    # -- Last model per profile --
    def get_last_model(self, profile):
        return self.data.get("profiles", {}).get(profile, {}).get("last_model")

    def set_last_model(self, profile, model):
        self.data.setdefault("profiles", {}).setdefault(profile, {})
        self.data["profiles"][profile]["last_model"] = model
        self.save()

    # -- Last session per profile --
    def get_last_session(self, profile):
        return self.data.get("profiles", {}).get(profile, {}).get("last_session")

    def set_last_session(self, profile, session_id):
        self.data.setdefault("profiles", {}).setdefault(profile, {})
        self.data["profiles"][profile]["last_session"] = session_id
        self.save()


cache = Cache()


# ── Profile 发现 ─────────────────────────────────────────────────
def discover_profiles():
    """扫描 ~/.hermes/profiles/ 目录获取可用 Profile。"""
    profiles = []
    profiles_dir = HERMES_DATA / "profiles"
    if profiles_dir.is_dir():
        for p in sorted(profiles_dir.iterdir()):
            if p.is_dir() and (p / ".env").exists():
                profiles.append(p.name)
    # default profile 始终可用（使用根配置）
    if "default" not in profiles:
        profiles.insert(0, "default")
    return profiles if profiles else ["default"]


# ── API 调用 ─────────────────────────────────────────────────────

def _get_global_key():
    """自动从 ~/.hermes/.api_key 发现全局 Gateway Key。

    Session 管理 API (/api/sessions) 需要全局 Key 而非 Profile Key。
    部署脚本 deploy_hermes.sh 会在首次部署时将全局 Key 写入该文件。
    """
    key_file = HERMES_DATA / ".api_key"
    if key_file.exists():
        return key_file.read_text().strip()
    return None


def _api(method, path, api_key, **kwargs):
    """通用 HTTP 请求封装。返回 (ok, result)。"""
    url = f"{BASE_URL}{path}"
    headers = {"Authorization": f"Bearer {api_key}"}
    headers.update(kwargs.pop("headers", {}))

    if DEBUG:
        print(_c(f"\n[DEBUG] {method} {url}", "dim"))

    try:
        r = requests.request(method, url, headers=headers, timeout=30, **kwargs)
    except requests.ConnectionError:
        return False, "无法连接 Hermes 服务 — 请确认 Docker 容器正在运行"
    except requests.Timeout:
        return False, "请求超时"

    if r.status_code == 401:
        return False, "API Key 无效 (401)"
    if r.status_code == 404:
        return False, "端点不存在 (404)"
    if not r.ok:
        detail = r.text[:300]
        return False, f"HTTP {r.status_code}: {detail}"

    if DEBUG:
        body = r.text[:500]
        print(_c(f"[DEBUG] <- {r.status_code} | {body}", "dim"))

    return True, r


def validate_key(profile, api_key):
    """调用 /p/<profile>/v1/models 验证 API Key 有效性。"""
    ok, result = _api("GET", f"/p/{profile}/v1/models", api_key)
    if ok:
        try:
            return True, result.json()
        except (ValueError, KeyError):
            return True, None
    return False, result


def list_models(profile, api_key):
    """获取 Profile 可用的模型列表。"""
    ok, result = _api("GET", f"/p/{profile}/v1/models", api_key)
    if ok:
        try:
            data = result.json()
            items = data.get("data", data) if isinstance(data, dict) else data
            if isinstance(items, list):
                return [m.get("id", str(m)) for m in items]
        except (ValueError, KeyError):
            pass
    return []


def list_sessions(profile, api_key):
    """获取 Profile 下所有 Session（仅本 Profile 可见）。

    使用 profile-scoped 端点 /p/<profile>/api/sessions。
    """
    ok, result = _api("GET", f"/p/{profile}/api/sessions", api_key)
    if ok:
        try:
            data = result.json()
            if isinstance(data, dict):
                sessions = data.get("data", data.get("sessions", []))
            elif isinstance(data, list):
                sessions = data
            else:
                sessions = []
            return sessions
        except (ValueError, KeyError):
            pass
    return []


def create_session(profile, api_key, title=""):
    """创建新 Session，返回 session_id。"""
    body = {"profile": profile}
    if title:
        body["title"] = title
    ok, result = _api("POST", f"/p/{profile}/api/sessions", api_key, json=body)
    if ok:
        try:
            data = result.json()
            session = data.get("session", data)
            sid = session.get("id") or session.get("session_id")
            if sid:
                return sid
        except (ValueError, KeyError):
            pass
    return None


def chat_stream(profile, api_key, model, messages, session_id=None):
    """发送 streaming chat 请求，逐 token 输出。返回 (reply_text, stats_dict)。"""
    url = f"{BASE_URL}/p/{profile}/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if session_id:
        headers["X-Hermes-Session-Id"] = session_id

    body = {"model": model, "messages": messages, "stream": True}

    if DEBUG:
        print(_c(f"\n[DEBUG] POST {url}", "dim"))

    try:
        r = requests.post(url, headers=headers, json=body, stream=True, timeout=120)
        r.raise_for_status()
    except requests.RequestException as e:
        print(_c(f"\n请求失败: {e}", "red"))
        return None, None

    t_start = time.time()
    print()
    print(_c("Hermes › ", "green", "bold"), end="", flush=True)

    full = []
    tool_calls = {}  # idx → {name, args}
    usage = None

    for line in r.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data: "):
            continue
        data = line[6:]
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
            delta = chunk.get("choices", [{}])[0].get("delta", {})

            # 文本内容
            content = delta.get("content", "")
            if content:
                print(content, end="", flush=True)
                full.append(content)

            # 工具调用
            for tc in delta.get("tool_calls", []):
                idx = tc.get("index", 0)
                if idx not in tool_calls:
                    tool_calls[idx] = {"name": "", "args": ""}
                fn = tc.get("function", {})
                if fn.get("name"):
                    tool_calls[idx]["name"] = fn["name"]
                if fn.get("arguments"):
                    tool_calls[idx]["args"] += fn["arguments"]

            # usage（最后一个有效 chunk）
            if "usage" in chunk:
                usage = chunk["usage"]
        except (json.JSONDecodeError, KeyError, IndexError):
            continue

    elapsed = time.time() - t_start

    # ---- 工具调用记录 ----
    if tool_calls:
        print()
        for tc in tool_calls.values():
            name = tc["name"] or "unknown"
            args_str = tc["args"][:120] if tc["args"] else ""
            print(_c(f"  🔧 {name}", "yellow"), end="")
            if args_str:
                print(_c(f"  {args_str}", "dim"))

    # ---- 耗时 + Token 统计 ----
    stats_parts = [f"⏱ {elapsed:.1f}s"]
    if usage:
        pt = usage.get("prompt_tokens", 0)
        ct = usage.get("completion_tokens", 0)
        stats_parts.append(f"↑{pt} ↓{ct} tokens")
    print(_c("  " + " · ".join(stats_parts), "dim"))

    return "".join(full), {"elapsed": elapsed, "usage": usage, "tool_calls": tool_calls}


# ── Session 深度操作 ────────────────────────────────────────────────
def get_session_messages(profile, session_id, api_key, limit=50):
    """获取会话历史消息。"""
    if not session_id:
        return None
    ok, result = _api("GET", f"/p/{profile}/api/sessions/{session_id}/messages?limit={limit}", api_key)
    if ok:
        try:
            data = result.json()
            return data.get("data", [])
        except (ValueError, KeyError):
            pass
    return None


def fork_session(profile, session_id, api_key):
    """分支会话，返回新 session_id。"""
    ok, result = _api("POST", f"/p/{profile}/api/sessions/{session_id}/fork", api_key, json={})
    if ok:
        try:
            data = result.json()
            session = data.get("session", data)
            return session.get("id") or session.get("session_id")
        except (ValueError, KeyError):
            pass
    return None


def rename_session(profile, session_id, title, api_key):
    """重命名会话。"""
    ok, _ = _api("PATCH", f"/p/{profile}/api/sessions/{session_id}", api_key, json={"title": title})
    return ok


def get_skills(profile, api_key):
    """获取 Profile 下已安装的 Skills 列表。"""
    ok, result = _api("GET", f"/p/{profile}/v1/skills", api_key)
    if ok:
        try:
            data = result.json()
            return data.get("data", [])
        except (ValueError, KeyError):
            pass
    return None


# ── 交互流程 ─────────────────────────────────────────────────────
def _header(text):
    print()
    print(_c(f"══ {text} " + "═" * 50, "cyan", "bold"))


def select_profile():
    """步骤 1: 罗列 Profile，让用户选择。"""
    profiles = discover_profiles()
    last = cache.data.get("last_profile")

    _header("选择 Profile")

    for i, p in enumerate(profiles, 1):
        tag = ""
        if p == last:
            tag = _c(" ← 上次", "dim")
        has_key = _c(" [KEY]", "green") if cache.get_key(p) else ""
        print(f"  {_c(str(i), 'cyan')}. {_c(p, 'bold')}{has_key}{tag}")

    print()
    print(_c("  输入序号选择，q 退出", "dim"))

    while True:
        try:
            choice = input(_c("profile › ", "yellow", "bold")).strip()
            if choice.lower() in ("q", "quit", "exit"):
                print(_c("再见!", "cyan"))
                sys.exit(0)
            idx = int(choice) - 1
            if 0 <= idx < len(profiles):
                profile = profiles[idx]
                cache.data["last_profile"] = profile
                cache.save()
                return profile
            print(_c("无效序号", "red"))
        except ValueError:
            print(_c("请输入数字", "red"))


def auth_flow(profile):
    """步骤 2: 检查/输入 API Key，验证权限。"""
    cached_key = cache.get_key(profile)

    if cached_key:
        print(_c(f"\n验证 {profile} 缓存的 API Key ...", "dim"), end=" ")
        ok, models = validate_key(profile, cached_key)
        if ok:
            print(_c("有效", "green"))
            return cached_key, models
        else:
            print(_c(f"失效: {models}", "yellow"))
            cache.clear_key(profile)

    print(_c(f"\n输入 {profile} Profile 的 API Key:", "yellow"))
    print(_c("  (可在 ~/.hermes/profiles/<name>/.env 中找到 API_SERVER_KEY)", "dim"))
    print(_c("  输入 q 退出，s 跳过返回选 Profile", "dim"))

    while True:
        api_key = input(_c("key › ", "yellow", "bold")).strip()
        if not api_key:
            continue
        if api_key.lower() == "q":
            print(_c("已退出", "yellow"))
            sys.exit(0)
        if api_key.lower() == "s":
            print(_c("跳过", "yellow"))
            return None, None
        ok, models = validate_key(profile, api_key)
        if ok:
            cache.set_key(profile, api_key)
            print(_c("验证通过，已缓存", "green"))
            return api_key, models
        else:
            print(_c(f"验证失败: {models}", "red"))


def select_model(profile, api_key, models_data):
    """列出模型，让用户选择。"""
    models = []
    if models_data and isinstance(models_data, dict):
        data = models_data.get("data", [])
        models = [m.get("id", "") for m in data if m.get("id")]
    if not models:
        models = list_models(profile, api_key)

    if not models:
        print(_c("⚠ 无法获取模型列表，使用 'default'", "yellow"))
        return "default"

    last_model = cache.get_last_model(profile)

    _header("选择模型")
    for i, m in enumerate(models, 1):
        tag = _c(" ← 上次", "dim") if m == last_model else ""
        print(f"  {_c(str(i), 'cyan')}. {_c(m, 'bold')}{tag}")

    if len(models) == 1:
        print(_c(f"自动选择: {models[0]}", "green"))
        return models[0]

    print(_c("  回车 = 上次模型，输入序号选择", "dim"))

    while True:
        choice = input(_c("model › ", "yellow", "bold")).strip()
        if not choice and last_model:
            return last_model
        try:
            idx = int(choice) - 1
            if 0 <= idx < len(models):
                model = models[idx]
                cache.set_last_model(profile, model)
                return model
        except ValueError:
            pass
        print(_c("无效选择", "red"))


def session_flow(profile, api_key):
    """步骤 3-5: 新开话题或选择已有话题。

    使用 profile-scoped 端点 /p/<profile>/api/sessions，自动隔离 Profile。
    """
    sessions = list_sessions(profile, api_key)

    _header(f"Session 管理 — {profile}")

    if sessions:
        print(_c("已有话题:", "bold"))
        print()
        for i, s in enumerate(sessions, 1):
            sid = s.get("id", s.get("session_id", "?"))
            title = s.get("title") or s.get("preview") or "未命名话题"
            count = s.get("message_count", s.get("msg_count", 0))
            created = s.get("started_at", s.get("created_at", s.get("created", "")))
            if isinstance(created, (int, float)):
                created = datetime.datetime.fromtimestamp(created).strftime("%Y-%m-%d")
            elif created:
                created = str(created)[:10]
            print(f"  {_c(str(i), 'cyan')}. {_c(title, 'bold')}  {_c(f'[{count} 条消息]', 'dim')}")
            print(f"     {_c(sid, 'dim')}  {created}")
        print()

    print(f"  {_c('N', 'cyan')}. 开启新话题")
    if sessions:
        print(f"  {_c(f'1-{len(sessions)}', 'dim')}. 选择已有话题继续")
    print(f"  {_c('B', 'cyan')}. 返回 Profile 选择")

    while True:
        choice = input(_c("\nsession › ", "yellow", "bold")).strip()

        if choice.lower() == "n":
            print(_c("创建新 Session ...", "cyan"), end=" ")
            sid = create_session(profile, api_key)
            if sid:
                cache.set_last_session(profile, sid)
                print(_c(f"已创建: {sid}", "green"))
                return sid, True
            else:
                print(_c("创建失败，将以无 Session 模式继续", "yellow"))
                return None, True

        if choice.lower() == "b":
            return "BACK", False

        if sessions:
            try:
                idx = int(choice) - 1
                if 0 <= idx < len(sessions):
                    s = sessions[idx]
                    sid = s.get("id", s.get("session_id"))
                    title = s.get("title") or s.get("preview") or "未命名"
                    cache.set_last_session(profile, sid)
                    print(_c(f"已选择: {title} ({sid})", "green"))
                    return sid, False
            except ValueError:
                pass

        print(_c("无效选择", "red"))


def chat_loop(profile, api_key, session_id, model):
    """步骤 4/5: 一问一答的 CHAT 模式，支持 streaming。"""
    messages = []  # 当前轮对话（仅本次新建时有意义）
    sid = [session_id]  # 可变引用，/fork 时可更新

    _header("对话模式")
    print(_c(f"  Profile : {profile}", "dim"))
    print(_c(f"  Model   : {model}", "dim"))

    # ── 选中已有 Session 时，自动加载历史 ──
    if sid[0]:
        history = get_session_messages(profile, sid[0], api_key, limit=50)
        if history:
            session_title = ""  # 从 session 列表获取（可选）
            print(_c(f"  Session : {sid[0]} — 加载 {len(history)} 条历史消息", "dim"))
            print()
            print(_c("  ── 历史消息 ──", "cyan"))
            for m in history:
                role = m.get("role", "?")
                content = m.get("content", "")
                ts = m.get("timestamp", m.get("created_at", m.get("created", "")))
                if isinstance(ts, (int, float)):
                    ts = datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")
                elif ts:
                    ts = str(ts)[:16]

                if role == "user":
                    print()
                    print(_c(f"  👤 [{ts}]", "blue", "bold"))
                    print(_c(f"  {content}", "blue"))
                elif role == "assistant":
                    print()
                    print(_c(f"  🤖 [{ts}]", "green", "bold"))
                    for line in content.split("\n"):
                        print(_c(f"  {line}", "green"))
                elif role == "system":
                    print(_c(f"\n  ⚙ [{ts}] {content[:120]}", "dim"))
                elif role == "tool":
                    print(_c(f"\n  🔧 [{ts}] {content[:120]}", "yellow", "dim"))
            print()
            print(_c("  ── 以上为历史消息，继续输入对话 ──", "cyan"))
        else:
            print(_c(f"  Session : {sid[0]}", "dim"))
    else:
        print(_c(f"  Session : {sid[0] or '(新建)'}", "dim"))

    print()
    print(_c("输入消息开始对话", "cyan"))
    print(_c("输入 退出 | /help | /clear | /fork | /rename | /skills", "dim"))

    while True:
        try:
            user_input = input(_c("\nYou › ", "blue", "bold")).strip()
        except (EOFError, KeyboardInterrupt):
            print(_c("\n返回 ...", "cyan"))
            return

        if not user_input:
            continue

        # ── 命令处理 ──
        cmd = user_input.lower()
        if cmd in ("退出", "exit", "quit", "/quit", "/q"):
            print(_c("返回 ...", "cyan"))
            return

        if cmd in ("/help", "help", "帮助"):
            print(_c("""
  命令:
    /help         帮助
    /clear        清空本轮对话上下文
    /session      显示 Session ID
    /model        显示当前模型
    /profile      显示当前 Profile
    /skills       列出可用的 AI Skills
    /fork         分支当前话题（叉开不污染历史）
    /rename <标题> 重命名当前话题
    /keyreset     清除缓存的 API Key
    退出          返回 Session 选择
""", "dim"))
            continue

        if cmd in ("/clear", "clear"):
            messages.clear()
            print(_c("上下文已清空", "green"))
            continue

        if cmd in ("/session",):
            print(_c(f"Session ID: {sid[0] or '(无)'}", "dim"))
            continue

        if cmd in ("/model",):
            print(_c(f"Model: {model}", "dim"))
            continue

        if cmd in ("/profile",):
            print(_c(f"Profile: {profile}", "dim"))
            continue

        if cmd in ("/keyreset",):
            cache.clear_key(profile)
            print(_c("已清除缓存的 API Key", "yellow"))
            continue

        if cmd in ("/skills",):
            print()
            skills = get_skills(profile, api_key)
            if skills is None:
                print(_c("无法获取 Skills 列表", "red"))
            elif not skills:
                print(_c("当前 Profile 无可用 Skills", "dim"))
            else:
                _header("Skills 列表")
                groups = defaultdict(list)
                for s in skills:
                    groups[s.get("category", "uncategorized")].append(s)
                for cat in sorted(groups):
                    print(_c(f"\n  [{cat}]", "yellow", "bold"))
                    for s in groups[cat]:
                        name = s.get("name", "?")
                        desc = s.get("description", "")
                        print(f"    {_c(name, 'green')}")
                        if desc:
                            print(f"      {desc[:100]}")
            continue

        if cmd in ("/fork",):
            if not sid[0]:
                print(_c("当前无 Session，无法分支", "yellow"))
                continue
            new_sid = fork_session(profile, sid[0], api_key)
            if new_sid:
                old_id = sid[0]
                sid[0] = new_sid
                cache.set_last_session(profile, new_sid)
                print(_c(f"\n⫧ 话题已分支", "green"))
                print(_c(f"  旧: {old_id}", "dim"))
                print(_c(f"  新: {new_sid} ← 当前", "green"))
            else:
                print(_c("分支失败", "red"))
            continue

        if cmd.startswith("/rename"):
            if not sid[0]:
                print(_c("当前无 Session，无法重命名", "yellow"))
                continue
            title = user_input.strip()
            title = title[7:].strip()  # 去掉 "/rename" (7 字符)
            if not title:
                print(_c("用法: /rename <新标题>", "yellow"))
                continue
            if rename_session(profile, sid[0], title, api_key):
                print(_c(f"✓ 话题已重命名为: {title}", "green"))
            else:
                print(_c("重命名失败", "red"))
            continue

        # ── 发送消息 ──
        messages.append({"role": "user", "content": user_input})
        reply, stats = chat_stream(profile, api_key, model, messages, sid[0])

        if reply:
            messages.append({"role": "assistant", "content": reply})


# ── 主入口 ────────────────────────────────────────────────────────
def main():
    # Banner
    print()
    print(_c("  ╔══════════════════════════════════╗", "cyan"))
    print(_c("  ║   Hermes Chat — CLI 客户端       ║", "cyan", "bold"))
    print(_c("  ║   API 基础访问示范               ║", "cyan"))
    print(_c("  ╚══════════════════════════════════╝", "cyan"))

    # 健康检查
    try:
        r = requests.get(f"{BASE_URL}/health", timeout=5)
        if r.ok:
            data = r.json()
            print(_c(f"\nGateway v{data.get('version', '?')} 已连接", "green"))
    except Exception:
        print(_c("\n无法连接 Hermes — 请确认 Docker 容器运行中", "red"))
        print(_c("  docker ps | grep hermes", "dim"))
        return

    # 获取全局 Gateway Key（用于 Session 管理 API）
    global_key = _get_global_key()
    if not global_key:
        print(_c("⚠ 未找到全局 Gateway Key (~/.hermes/.api_key)", "yellow"))
        print(_c("  Session 管理功能将不可用，只能创建新话题", "yellow"))
        print(_c("  可手动创建: echo '<key>' > ~/.hermes/.api_key", "dim"))
        print()
        # 允许继续，只是无 session 管理
    elif DEBUG:
        print(_c(f"全局 Key: {global_key[:16]}...", "dim"))

    while True:
        # 1. 选择 Profile
        profile = select_profile()

        # 2. API Key 认证
        api_key, models_data = auth_flow(profile)
        if api_key is None:
            continue  # User skipped — back to profile selection

        # 3. 选择模型
        model = select_model(profile, api_key, models_data)

        while True:
            # 4/5. Session 管理（使用 Profile Key，自动隔离 Profile）
            result = session_flow(profile, api_key)
            if result[0] == "BACK":
                break  # 返回步骤 1

            session_id, _ = result

            # 6. 进入对话
            chat_loop(profile, api_key, session_id, model)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(_c("\n\n再见!", "cyan"))
        sys.exit(0)
