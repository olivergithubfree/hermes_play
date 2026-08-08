#!/usr/bin/env python3
"""Hermes Insights HTML Report Generator.

Queries the Hermes gateway API across all profiles and produces a
self-contained HTML insights report that strictly replicates the
Hermes WebUI Insights page design.

Usage:
    python3 hermes_insights.py [--days 30] [--output report.html]
"""

import argparse
import datetime
from html import escape as html_escape
import json
import os
import sys
import time
import urllib.request
import urllib.error
from collections import Counter, defaultdict
from pathlib import Path

# ── Profile definitions ──────────────────────────────────────────
# All keys are read exclusively from .hermes_cache.json.

SCRIPT_DIR = Path(__file__).resolve().parent
CACHE_FILE = SCRIPT_DIR / ".hermes_cache.json"


def _load_profiles():
    """Build PROFILES dict from .hermes_cache.json only. No hardcoded keys."""
    profiles = {"ALL": {"key": None, "base_path": ""}}

    if not CACHE_FILE.exists():
        print("  [WARN] .hermes_cache.json not found — no profiles available",
              file=sys.stderr)
        return profiles

    try:
        data = json.loads(CACHE_FILE.read_text())
    except (json.JSONDecodeError, OSError) as e:
        print(f"  [WARN] Failed to read .hermes_cache.json: {e}", file=sys.stderr)
        return profiles

    for name, info in data.get("profiles", {}).items():
        key = info.get("api_key")
        if not key:
            print(f"  [WARN] Profile '{name}' has no api_key in cache — skipping",
                  file=sys.stderr)
            continue
        base_path = "" if name == "default" else f"/p/{name}"
        profiles[name] = {"key": key, "base_path": base_path}

    return profiles


PROFILES = _load_profiles()

# ── Helpers ───────────────────────────────────────────────────────

def fmt_num(n):
    """Format number with thousand separators / human-readable."""
    if n is None:
        return "0"
    n = int(n)
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)


def fmt_cost(c):
    """Format USD cost."""
    if c is None or c == 0:
        return "$0.00"
    v = float(c)
    if v < 0.01:
        return f"${v:.4f}"
    return f"${v:.2f}"


def fmt_pct(v):
    """Format percentage."""
    if v is None:
        return "—"
    return f"{int(v)}%"


def http_get(url, headers=None, timeout=15):
    """GET request returning (parsed JSON, status_code) or (None, code) on failure."""
    req = urllib.request.Request(url)
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode()), resp.status
    except urllib.error.HTTPError as e:
        return None, e.code
    except urllib.error.URLError as e:
        print(f"  [WARN] {url}: {e}", file=sys.stderr)
        return None, 0


def ts_to_date(ts):
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")
    except Exception:
        return ""


def ts_to_dt(ts):
    try:
        return datetime.datetime.fromtimestamp(float(ts))
    except Exception:
        return None


def _compute_stats(sessions):
    """Compute complete stats dict for a list of sessions."""
    if not sessions:
        return {
            "count": 0, "messages": 0, "input_tokens": 0, "output_tokens": 0,
            "cache_read_tokens": 0, "total_tokens": 0, "cost": 0, "tool_calls": 0,
            "models": {}, "platforms": {}, "platforms_list": [],
            "daily": {}, "dow_activity": {}, "hod_activity": {}, "notable": {},
            "skill_usage": {},
        }

    total_input = sum(s.get("input_tokens", 0) or 0 for s in sessions)
    total_output = sum(s.get("output_tokens", 0) or 0 for s in sessions)
    total_cache = sum(s.get("cache_read_tokens", 0) or 0 for s in sessions)
    total_cost = sum(s.get("estimated_cost_usd", 0) or 0 for s in sessions)

    stats = {
        "count": len(sessions),
        "messages": sum(s.get("message_count", 0) or 0 for s in sessions),
        "input_tokens": total_input,
        "output_tokens": total_output,
        "cache_read_tokens": total_cache,
        "total_tokens": total_input + total_output,
        "cost": total_cost,
        "tool_calls": sum(s.get("tool_call_count", 0) or 0 for s in sessions),
    }

    # Models
    models = defaultdict(lambda: {"sessions": 0, "input_tokens": 0, "output_tokens": 0,
                                    "cache_read_tokens": 0, "total_tokens": 0, "cost": 0})
    for s in sessions:
        m = s.get("model", "unknown") or "unknown"
        models[m]["sessions"] += 1
        models[m]["input_tokens"] += s.get("input_tokens", 0) or 0
        models[m]["output_tokens"] += s.get("output_tokens", 0) or 0
        models[m]["cache_read_tokens"] += s.get("cache_read_tokens", 0) or 0
        models[m]["total_tokens"] += (s.get("input_tokens", 0) or 0) + (s.get("output_tokens", 0) or 0)
        models[m]["cost"] += s.get("estimated_cost_usd", 0) or 0

    for m in models:
        t = stats["total_tokens"]
        models[m]["token_share"] = round(models[m]["total_tokens"] / t * 100) if t > 0 else 0
        c = stats["cost"]
        models[m]["cost_share"] = round(models[m]["cost"] / c * 100) if c > 0 else 0
        it = models[m]["input_tokens"]
        cp = models[m]["cache_read_tokens"]
        models[m]["cache_pct"] = round(cp / (it + cp) * 100) if (it + cp) > 0 else 0

    # Platforms
    platforms = Counter()
    for s in sessions:
        src = s.get("source", "unknown") or "unknown"
        platforms[src] += 1

    # Activity by day & hour
    dow_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    dow_activity = Counter()
    hod_activity = Counter()
    for s in sessions:
        ts = s.get("started_at")
        if ts:
            try:
                dt = datetime.datetime.fromtimestamp(float(ts))
                dow_activity[dt.strftime("%a")] += 1
                hod_activity[dt.hour] += 1
            except Exception:
                pass

    # Daily tokens
    daily = defaultdict(lambda: {"input_tokens": 0, "output_tokens": 0, "sessions": 0, "cost": 0})
    for s in sessions:
        ts = s.get("started_at")
        if ts:
            date = ts_to_date(ts)
            if date:
                daily[date]["input_tokens"] += s.get("input_tokens", 0) or 0
                daily[date]["output_tokens"] += s.get("output_tokens", 0) or 0
                daily[date]["sessions"] += 1
                daily[date]["cost"] += s.get("estimated_cost_usd", 0) or 0

    # Notable sessions
    notable = {}
    if sessions:
        def _dur(s):
            return (s.get("ended_at") or 0) - (s.get("started_at") or 0)
        longest = max(sessions, key=_dur)
        dur = _dur(longest)
        notable["longest"] = {
            "id": longest.get("id", "")[:20],
            "duration": f"{int(dur // 3600)}h {int((dur % 3600) // 60)}m" if dur > 0 else "—",
            "model": longest.get("model", "unknown"),
        }
        most_msgs = max(sessions, key=lambda s: s.get("message_count", 0) or 0)
        notable["most_messages"] = {
            "id": most_msgs.get("id", "")[:20],
            "count": most_msgs.get("message_count", 0) or 0,
            "model": most_msgs.get("model", "unknown"),
        }
        most_tools = max(sessions, key=lambda s: s.get("tool_call_count", 0) or 0)
        notable["most_tools"] = {
            "id": most_tools.get("id", "")[:20],
            "count": most_tools.get("tool_call_count", 0) or 0,
            "model": most_tools.get("model", "unknown"),
        }
        most_tokens = max(sessions, key=lambda s: (s.get("input_tokens", 0) or 0) + (s.get("output_tokens", 0) or 0))
        notable["most_tokens"] = {
            "id": most_tokens.get("id", "")[:20],
            "count": (most_tokens.get("input_tokens", 0) or 0) + (most_tokens.get("output_tokens", 0) or 0),
            "model": most_tokens.get("model", "unknown"),
        }

    return {
        **stats,
        "models": dict(models),
        "platforms": dict(platforms),
        "platforms_list": sorted(platforms.items(), key=lambda x: -x[1]),
        "dow_activity": {d: dow_activity.get(d, 0) for d in dow_names},
        "hod_activity": {h: hod_activity.get(h, 0) for h in range(24)},
        "daily": dict(daily),
        "notable": notable,
        "skill_usage": dict(extract_skill_usage(sessions)),
    }


# ── System health ─────────────────────────────────────────────────

def get_system_health():
    """Return dict with cpu_pct, ram_used, ram_total, disk_used, disk_total,
    or None if unavailable."""
    try:
        import psutil
        cpu = psutil.cpu_percent(interval=0.1)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage(os.path.expanduser("~"))
        return {
            "cpu_pct": round(cpu, 1),
            "ram_used_gb": round(mem.used / (1024**3), 1),
            "ram_total_gb": round(mem.total / (1024**3), 1),
            "ram_pct": round(mem.percent, 1),
            "disk_used_gb": round(disk.used / (1024**3)),
            "disk_total_gb": round(disk.total / (1024**3)),
            "disk_pct": round(disk.percent, 1),
        }
    except ImportError:
        pass

    # Fallback: use shell commands (macOS / Linux)
    health = {}
    try:
        import subprocess
        # CPU
        out = subprocess.check_output(["top", "-l", "1", "-n", "0"], timeout=5, text=True, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            if "CPU usage" in line:
                parts = line.split(",")
                idle = float(parts[2].strip().replace("% idle", "").strip()) if len(parts) > 2 else 50
                health["cpu_pct"] = round(100 - idle, 1)
                break
        # Memory (macOS vm_stat)
        out = subprocess.check_output(["vm_stat"], timeout=5, text=True, stderr=subprocess.DEVNULL)
        page_size = 4096
        pages = {}
        for line in out.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                k = k.strip().replace('"', '')
                try:
                    pages[k] = int(v.strip().rstrip("."))
                except ValueError:
                    pass
        used = pages.get("Pages active", 0) + pages.get("Pages wired down", 0)
        free = pages.get("Pages free", 0) + pages.get("Pages inactive", 0) + pages.get("Pages speculative", 0)
        total_mem = (used + free) * page_size
        used_mem = used * page_size
        health["ram_used_gb"] = round(used_mem / (1024**3), 1)
        health["ram_total_gb"] = round(total_mem / (1024**3), 1)
        health["ram_pct"] = round(used_mem / total_mem * 100, 1) if total_mem > 0 else 0
        # Disk
        out = subprocess.check_output(["df", "-k", os.path.expanduser("~")], timeout=5, text=True)
        lines = out.strip().splitlines()
        if len(lines) > 1:
            parts = lines[1].split()
            total_kb = int(parts[1])
            used_kb = int(parts[2])
            health["disk_used_gb"] = round(used_kb / (1024**2))
            health["disk_total_gb"] = round(total_kb / (1024**2))
            health["disk_pct"] = round(used_kb / total_kb * 100, 1) if total_kb > 0 else 0
    except Exception:
        pass

    if not health:
        return None
    if "cpu_pct" not in health:
        health["cpu_pct"] = 0
    return health


# ── Data fetching ─────────────────────────────────────────────────

def _validate_key(gateway_base, key, base_path):
    """Quick check whether an API key is valid. Returns True if 200."""
    url = f"{gateway_base}{base_path}/api/sessions?limit=1"
    headers = {"Authorization": f"Bearer {key}"}
    _data, status = http_get(url, headers)
    return status == 200


def _save_profile_key(profile_name, key):
    """Persist a new key to .hermes_cache.json and update in-memory PROFILES."""
    try:
        if CACHE_FILE.exists():
            data = json.loads(CACHE_FILE.read_text())
        else:
            data = {}
        data.setdefault("profiles", {}).setdefault(profile_name, {})
        data["profiles"][profile_name]["api_key"] = key
        CACHE_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        CACHE_FILE.chmod(0o600)
        if profile_name in PROFILES:
            PROFILES[profile_name]["key"] = key
    except OSError as e:
        print(f"  [WARN] Could not save key to cache: {e}", file=sys.stderr)


def _prompt_for_key(gateway_base, profile_name, base_path):
    """Interactively ask user to enter a valid API key. Returns (key, True)
    on success, (None, False) on skip, or exits the process on quit."""
    print(f"\n  API Key for '{profile_name}' is invalid (401 Unauthorized).",
          file=sys.stderr)
    print(f"  Find it in ~/.hermes/profiles/{profile_name}/.env"
          f"  as API_SERVER_KEY", file=sys.stderr)
    print(f"  Enter new key, [s]kip profile, or [q]uit:", file=sys.stderr)

    while True:
        try:
            choice = input(f"  [{profile_name}] key › ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n  Exiting.", file=sys.stderr)
            sys.exit(1)

        if not choice:
            continue
        if choice.lower() == "s":
            print(f"  Skipping profile '{profile_name}'.", file=sys.stderr)
            return None, False
        if choice.lower() == "q":
            print("  Exiting.", file=sys.stderr)
            sys.exit(0)

        if _validate_key(gateway_base, choice, base_path):
            _save_profile_key(profile_name, choice)
            print(f"  Key valid — saved to .hermes_cache.json", file=sys.stderr)
            return choice, True
        else:
            print(f"  Key still invalid. Try again, [s]kip, or [q]uit:",
                  file=sys.stderr)


def fetch_profile_sessions(gateway_base, key, base_path, days, profile_name=""):
    """Fetch sessions from a single profile. Prompts for new key on 401."""
    url = f"{gateway_base}{base_path}/api/sessions?limit=500"
    headers = {"Authorization": f"Bearer {key}"}
    data, status = http_get(url, headers)

    if status == 401:
        new_key, ok = _prompt_for_key(
            gateway_base, profile_name or base_path.strip("/") or "default",
            base_path)
        if ok:
            headers = {"Authorization": f"Bearer {new_key}"}
            data, status = http_get(url, headers)
        else:
            return []

    if not data or not isinstance(data, dict) or "data" not in data:
        return []
    sessions = data["data"]
    cutoff = time.time() - days * 86400
    return [s for s in sessions
            if (s.get("last_active") or s.get("started_at") or 0) >= cutoff]


def extract_skill_usage(sessions):
    """Extract skill usage counts from a list of sessions."""
    skill_counter = Counter()
    for s in sessions:
        skills = s.get("skills") or s.get("skill_usage") or []
        for sk in skills:
            name = sk if isinstance(sk, str) else sk.get("name", "unknown")
            skill_counter[name] += 1
    return skill_counter


def fetch_tool_breakdown(gateway_base, key, base_path, sessions, max_query=20):
    """Get per-tool call counts by querying session messages.
    Only queries sessions that have tool_call_count > 0, limited to max_query."""
    tool_counts = Counter()
    headers = {"Authorization": f"Bearer {key}"}
    candidates = [s for s in sessions if (s.get("tool_call_count", 0) or 0) > 0]
    # Prioritize sessions with the most tool calls
    candidates.sort(key=lambda s: s.get("tool_call_count", 0) or 0, reverse=True)
    for s in candidates[:max_query]:
        sid = s.get("id")
        url = f"{gateway_base}{base_path}/api/sessions/{sid}/messages"
        data, _status = http_get(url, headers)
        if not data:
            continue
        msgs = data.get("data") or data.get("messages") or []
        for m in msgs:
            role = m.get("role", "")
            if role == "tool":
                name = m.get("name", "unknown")
                tool_counts[name] += 1
            elif role == "assistant":
                for t in m.get("tool_calls") or []:
                    name = t.get("function", {}).get("name", "unknown")
                    tool_counts[name] += 1
    return tool_counts


def fetch_all_data(gateway_base, days):
    """Fetch and aggregate data from all profiles."""
    all_sessions = []
    profile_data = {}
    all_tool_counts = Counter()

    for pname, pinfo in PROFILES.items():
        if pname == "ALL":
            continue
        key = pinfo["key"]
        base_path = pinfo["base_path"]
        print(f"  Fetching profile: {pname} ({base_path or '/'}) ...", file=sys.stderr)

        sessions = fetch_profile_sessions(gateway_base, key, base_path, days, pname)
        # Compute full per-profile stats (includes models, daily, notable, etc.)
        pstats = _compute_stats(sessions)
        profile_data[pname] = pstats
        all_sessions.extend(sessions)

        # Fetch tool breakdown for this profile
        tc = fetch_tool_breakdown(gateway_base, key, base_path, sessions)
        all_tool_counts.update(tc)
        profile_data[pname]["tools"] = dict(tc)

    # Deduplicate by id
    seen = set()
    unique = []
    for s in all_sessions:
        sid = s.get("id")
        if sid and sid not in seen:
            seen.add(sid)
            unique.append(s)
    all_sessions = unique

    # ALL = aggregated stats from deduplicated sessions
    total = _compute_stats(all_sessions)
    total["cache_hit_pct"] = (
        round(total["cache_read_tokens"] / (total["input_tokens"] + total["cache_read_tokens"]) * 100)
        if (total["input_tokens"] + total["cache_read_tokens"]) > 0 else None
    )
    total["tools"] = dict(all_tool_counts)

    return {
        "profiles": profile_data,
        "total": total,
        "tool_counts": all_tool_counts,
        "sessions": all_sessions,
        "days": days,
    }


# ── HTML rendering ────────────────────────────────────────────────

def render_html(data, system_health, days):
    total = data["total"]        # _compute_stats result — has models, daily, notable, etc.
    tool_counts = data["tool_counts"]

    gen_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ── Profile options ──
    profile_opts = "\n".join(
        f'                <option value="{n}">{n}</option>'
        for n in ["ALL"] + [p for p in PROFILES if p != "ALL"]
    )

    # ── System health HTML ──
    if system_health:
        cpu = system_health["cpu_pct"]
        ram_pct = system_health["ram_pct"]
        ram_used = system_health["ram_used_gb"]
        ram_total = system_health["ram_total_gb"]
        disk_pct = system_health["disk_pct"]
        disk_used = system_health["disk_used_gb"]
        disk_total = system_health["disk_total_gb"]
        sys_health_html = f"""    <section class="insights-card system-health-panel" id="systemHealthPanel">
      <div class="system-health-head">
        <div>
          <div class="insights-card-title">System health</div>
          <div class="system-health-sub">Current host resource usage</div>
        </div>
        <span class="system-health-status" id="systemHealthStatus">Snapshot</span>
      </div>
      <div class="system-health-metrics">
        <div class="system-health-metric">
          <div class="system-health-label"><span>CPU</span><span class="system-health-value">{cpu}%</span></div>
          <div class="system-health-bar" role="progressbar" aria-valuenow="{cpu}"><div class="system-health-bar-fill" style="width:{cpu}%"></div></div>
        </div>
        <div class="system-health-metric">
          <div class="system-health-label"><span>RAM</span><span class="system-health-value">{ram_used} GB / {ram_total} GB</span></div>
          <div class="system-health-bar" role="progressbar" aria-valuenow="{ram_pct}"><div class="system-health-bar-fill" style="width:{ram_pct}%"></div></div>
        </div>
        <div class="system-health-metric">
          <div class="system-health-label"><span>Disk</span><span class="system-health-value">{disk_used} GB / {disk_total} GB</span></div>
          <div class="system-health-bar" role="progressbar" aria-valuenow="{disk_pct}"><div class="system-health-bar-fill" style="width:{disk_pct}%"></div></div>
        </div>
      </div>
      <div class="system-health-foot">Resource snapshot at generation time; not live-updating.</div>
    </section>
"""
    else:
        sys_health_html = ""

    # ── Skill usage HTML ──
    skill_usage = total.get("skill_usage", {})
    if skill_usage:
        skill_rows = ""
        total_skill = sum(skill_usage.values()) or 1
        for sname, count in sorted(skill_usage.items(), key=lambda x: -x[1])[:10]:
            pct = round(count / total_skill * 100)
            sname_esc = html_escape(sname)
            skill_rows += f"""            <div class="insights-table-row"><span class="insights-model-name">{sname_esc}</span><span>{count}</span><span>{pct}%</span></div>
"""
        skill_html = f"""    <div class="insights-card" id="skillUsageCard">
      <div class="insights-card-title">Skill Usage</div>
      <div class="insights-table skill-usage-table">
        <div class="insights-table-head"><span>Skill</span><span>Uses</span><span>Share</span></div>
{skill_rows}      </div>
    </div>
"""
    else:
        skill_html = """    <div class="insights-card" id="skillUsageCard">
      <div class="insights-card-title">Skill Usage</div>
      <div class="insights-empty">No skill usage data yet</div>
      <div style="font-size:11px;color:var(--muted);margin-top:4px">Skills will appear here once used in conversations.</div>
    </div>
"""

    # ── Stats grid ──
    stats_html = f"""    <div class="insights-grid">
      <div class="insights-stat">
        <div class="insights-stat-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg></div>
        <div class="insights-stat-info"><div class="insights-stat-value" data-stat="sessions">{total['count']}</div><div class="insights-stat-label">Sessions</div></div>
      </div>
      <div class="insights-stat">
        <div class="insights-stat-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="9" x2="20" y2="9"></line><line x1="4" y1="15" x2="20" y2="15"></line><line x1="10" y1="3" x2="8" y2="21"></line><line x1="16" y1="3" x2="14" y2="21"></line></svg></div>
        <div class="insights-stat-info"><div class="insights-stat-value" data-stat="messages">{total['messages']}</div><div class="insights-stat-label">Messages</div></div>
      </div>
      <div class="insights-stat">
        <div class="insights-stat-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="2" ry="2"></rect><rect x="9" y="9" width="6" height="6"></rect><line x1="9" y1="1" x2="9" y2="4"></line><line x1="15" y1="1" x2="15" y2="4"></line><line x1="9" y1="20" x2="9" y2="23"></line><line x1="15" y1="20" x2="15" y2="23"></line><line x1="20" y1="9" x2="23" y2="9"></line><line x1="20" y1="14" x2="23" y2="14"></line><line x1="1" y1="9" x2="4" y2="9"></line><line x1="1" y1="14" x2="4" y2="14"></line></svg></div>
        <div class="insights-stat-info"><div class="insights-stat-value" data-stat="tokens">{fmt_num(total['total_tokens'])}</div><div class="insights-stat-label">Tokens</div></div>
      </div>
      <div class="insights-stat">
        <div class="insights-stat-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="1" x2="12" y2="23"></line><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"></path></svg></div>
        <div class="insights-stat-info"><div class="insights-stat-value" data-stat="cost">{fmt_cost(total['cost'])}</div><div class="insights-stat-label">Estimated Cost</div></div>
      </div>
    </div>
"""

    # ── Daily token bars (exact WebUI pattern: every day in range) ──
    today = datetime.date.today()
    all_dates = [(today - datetime.timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    daily = total.get("daily", {})

    max_tokens = 1
    for d in all_dates:
        if d in daily:
            t = daily[d]["input_tokens"] + daily[d]["output_tokens"]
            if t > max_tokens:
                max_tokens = t

    daily_bars = ""
    for i, d in enumerate(all_dates):
        dd = daily.get(d, {"input_tokens": 0, "output_tokens": 0, "sessions": 0, "cost": 0})
        inp = dd["input_tokens"]
        out = dd["output_tokens"]
        inp_pct = round(inp / max_tokens * 100, 1) if max_tokens > 0 else 0
        out_pct = round(out / max_tokens * 100, 1) if max_tokens > 0 else 0
        sessions_n = dd.get("sessions", 0)
        cost = dd.get("cost", 0)

        label = d[5:]  # MM-DD
        is_last = (i == len(all_dates) - 1)
        show_label = (i % 5 == 0) or is_last
        date_label = label if show_label else ""

        if inp == 0 and out == 0:
            title = f"{d} · 0 Input · 0 Output · N/A · 0 Sessions"
        else:
            cost_str = f"${cost:.4f}" if cost > 0 else "N/A"
            title = f"{d} · {fmt_num(inp)} Input · {fmt_num(out)} Output · {cost_str} · {sessions_n} Session{'s' if sessions_n != 1 else ''}"

        daily_bars += f"""      <div class="insights-daily-bar" title="{title}"><div class="insights-daily-stack" aria-label="{title}"><div class="insights-daily-bar-output" style="height:{out_pct}%"></div><div class="insights-daily-bar-input" style="height:{inp_pct}%"></div></div><span>{date_label}</span></div>
"""

    daily_html = f"""    <div class="insights-card" id="dailyChartCard">
      <div class="insights-card-title">Daily Tokens</div>
      <div class="insights-daily-token-chart">
{daily_bars}      </div>
      <div class="insights-daily-legend">
        <span><i class="insights-daily-legend-input"></i>Input</span>
        <span><i class="insights-daily-legend-output"></i>Output</span>
      </div>
    </div>
"""

    # ── Token breakdown ──
    total_tokens = total["total_tokens"]
    token_breakdown_html = f"""      <div class="insights-card" id="tokenBreakdownCard">
        <div class="insights-card-title">Token Breakdown</div>
        <div class="insights-token-row">
          <span class="insights-token-label">Input</span>
          <span class="insights-token-value">{fmt_num(total['input_tokens'])}</span>
        </div>
        <div class="insights-token-row">
          <span class="insights-token-label">Output</span>
          <span class="insights-token-value">{fmt_num(total['output_tokens'])}</span>
        </div>
        <div class="insights-token-row">
          <span class="insights-token-label">Cache Read</span>
          <span class="insights-token-value">{fmt_num(total['cache_read_tokens'])}</span>
        </div>
        <div class="insights-token-row insights-token-total">
          <span class="insights-token-label">Total</span>
          <span class="insights-token-value">{fmt_num(total_tokens)}</span>
        </div>
      </div>
"""

    # ── Models table ──
    model_rows = ""
    for mname, m in sorted(total["models"].items(), key=lambda x: -x[1]["total_tokens"]):
        cache_str = f'{fmt_pct(m["cache_pct"])}' if m["cache_read_tokens"] > 0 else "—"
        mname_esc = html_escape(mname)
        model_rows += f"""          <div class="insights-table-row"><span class="insights-model-name" title="{mname_esc}">{mname_esc}</span><span>{m["sessions"]}</span><span class="insights-model-tokens" title="{mname_esc} · {fmt_num(m['input_tokens'])} Input · {fmt_num(m['output_tokens'])} Output">{fmt_num(m['total_tokens'])}</span><span class="insights-model-cache" title="Prompt-cache hit rate: {fmt_num(m['cache_read_tokens'])}">{cache_str}</span><span class="insights-model-cost">{fmt_cost(m['cost'])}</span><span>{m['token_share']}%</span></div>
"""

    models_html = f"""      <div class="insights-card" id="modelsCard">
        <div class="insights-card-title">Models</div>
        <div class="insights-table insights-model-table">
          <div class="insights-table-head"><span>Model</span><span>Sessions</span><span>Tokens</span><span title="Prompt-cache hit rate">Cache</span><span>Cost</span><span>Share</span></div>
{model_rows}        </div>
      </div>
"""

    # ── Activity by Day ──
    dow = total.get("dow_activity", {})
    dow_keys = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    max_dow = max(dow.values()) if dow else 1
    dow_rows = ""
    for dk in dow_keys:
        v = dow.get(dk, 0)
        w = round(v / max_dow * 100) if max_dow > 0 else 0
        dow_rows += f"""          <div class="insights-bar-row"><span class="insights-bar-label">{dk}</span><div class="insights-bar-track"><div class="insights-bar-fill" style="width:{w}%"></div></div><span class="insights-bar-value">{v}</span></div>
"""

    dow_html = f"""    <div class="insights-card" id="dowCard">
      <div class="insights-card-title">Activity by Day</div>
      <div class="insights-bars">
{dow_rows}      </div>
    </div>
"""

    # ── Activity by Hour ──
    hod = total.get("hod_activity", {})
    max_hod = max(hod.values()) if hod else 1
    peak_hour = max(hod, key=lambda h: hod.get(h, 0)) if (hod and max_hod > 0) else 0
    hod_rows = ""
    for h in range(24):
        v = hod.get(h, 0)
        w = round(v / max_hod * 100) if max_hod > 0 else 0
        peak_class = " insights-bar-peak" if (v > 0 and h == peak_hour) else ""
        hod_rows += f"""          <div class="insights-bar-row"><span class="insights-bar-label">{h:02d}</span><div class="insights-bar-track"><div class="insights-bar-fill{peak_class}" style="width:{w}%"></div></div><span class="insights-bar-value">{v}</span></div>
"""

    hod_html = f"""    <div class="insights-card" id="hodCard">
      <div class="insights-card-title">Activity by Hour <span style="font-weight:400;font-size:11px;color:var(--muted)">Peak: {peak_hour}:00</span></div>
      <div class="insights-bars">
{hod_rows}      </div>
    </div>
"""

    # ── Platforms ──
    platforms_list = total.get("platforms_list", [])
    platform_rows = ""
    for pname, count in platforms_list:
        pname_esc = html_escape(pname)
        platform_rows += f"""          <div class="insights-table-row"><span class="insights-model-name">{pname_esc}</span><span>{count}</span></div>
"""
    platforms_html = f"""    <div class="insights-card" id="platformsCard">
      <div class="insights-card-title">Platforms</div>
      <div class="insights-table">
        <div class="insights-table-head"><span>Platform</span><span>Sessions</span></div>
{platform_rows}      </div>
    </div>
"""

    # ── Top Tools ──
    total_tc = sum(tool_counts.values()) or 1
    tools_rows = ""
    for tname, count in tool_counts.most_common(20):
        pct = round(count / total_tc * 100, 1)
        tname_esc = html_escape(tname)
        tools_rows += f"""          <div class="insights-table-row"><span class="insights-model-name" title="{tname_esc}">{tname_esc}</span><span>{count}</span><span>{pct}%</span></div>
"""
    tools_empty = '        <div class="insights-empty">No tool calls recorded</div>'
    tools_body = tools_rows if tools_rows else tools_empty
    top_tools_html = f"""    <div class="insights-card" id="topToolsCard">
      <div class="insights-card-title">Top Tools</div>
      <div class="insights-table insights-table-3col">
        <div class="insights-table-head"><span>Tool</span><span>Calls</span><span>Share</span></div>
{tools_body}      </div>
    </div>
"""

    # ── Notable Sessions ──
    notable = total.get("notable", {})
    if notable:
        n = notable
        notable_html = f"""    <div class="insights-card" id="notableCard">
      <div class="insights-card-title">Notable Sessions</div>
      <div class="insights-table insights-table-3col-wide">
        <div class="insights-table-head"><span>Metric</span><span>Value</span><span>Session</span></div>
        <div class="insights-table-row"><span style="color:var(--muted)">Longest session</span><span>{n['longest']['duration']}</span><span class="insights-model-name">{n['longest']['id']}…</span></div>
        <div class="insights-table-row"><span style="color:var(--muted)">Most messages</span><span>{n['most_messages']['count']} msgs</span><span class="insights-model-name">{n['most_messages']['id']}…</span></div>
        <div class="insights-table-row"><span style="color:var(--muted)">Most tool calls</span><span>{n['most_tools']['count']} calls</span><span class="insights-model-name">{n['most_tools']['id']}…</span></div>
        <div class="insights-table-row"><span style="color:var(--muted)">Most tokens</span><span>{fmt_num(n['most_tokens']['count'])}</span><span class="insights-model-name">{n['most_tokens']['id']}…</span></div>
      </div>
    </div>
"""
    else:
        notable_html = ""

    # ── Profile data for JS ──
    # Serialize per-profile stats (models, daily, notable, etc.) for dynamic switching.
    def _js_profile(p):
        """Extract JS-safe subset from a _compute_stats result."""
        return {
            "count": p.get("count", 0),
            "messages": p.get("messages", 0),
            "input_tokens": p.get("input_tokens", 0),
            "output_tokens": p.get("output_tokens", 0),
            "cache_read_tokens": p.get("cache_read_tokens", 0),
            "total_tokens": p.get("total_tokens", 0),
            "cost": p.get("cost", 0),
            "tool_calls": p.get("tool_calls", 0),
            "models": p.get("models", {}),
            "platforms": p.get("platforms", {}),
            "platforms_list": p.get("platforms_list", []),
            "daily": p.get("daily", {}),
            "dow_activity": p.get("dow_activity", {}),
            "hod_activity": p.get("hod_activity", {}),
            "notable": p.get("notable", {}),
            "skill_usage": p.get("skill_usage", {}),
            "tools": p.get("tools", {}),
        }

    profile_json = {}
    for pname, p in data["profiles"].items():
        profile_json[pname] = _js_profile(p)
    all_totals = _js_profile(total)

    # ── Assemble full HTML ──
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hermes Insights — {days}-Day Report</title>
<style>
/* ── WebUI Dark Theme CSS Variables ── */
:root {{
  --bg: #0D0D1A;
  --sidebar: #141425;
  --border: #2A2A45;
  --border2: rgba(255,255,255,0.14);
  --text: #FFF8DC;
  --muted: #C0C0C0;
  --accent: #FFD700;
  --blue: #4DD0E1;
  --gold: #FFBF00;
  --code-bg: #1A1A2E;
  --surface: #1A1A2E;
  --surface-2: #1A1A2E;
  --topbar-bg: rgba(20,20,37,.98);
  --main-bg: rgba(13,13,26,0.5);
  --accent-hover: #FFBF00;
  --accent-bg: rgba(255,215,0,0.08);
  --accent-bg-strong: rgba(255,215,0,0.15);
  --accent-text: #FFD700;
  --error: #EF5350;
  --success: #4CAF50;
  --warning: #FFA726;
  --info: #4DD0E1;
  --surface-subtle: rgba(255,255,255,.025);
  --surface-subtle-hover: rgba(255,255,255,.045);
  --border-subtle: rgba(255,255,255,.075);
  --border-muted: rgba(255,255,255,.12);
  --font-ui: -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,system-ui,sans-serif;
  font-family: var(--font-ui);
  font-size: 14px;
  line-height: 1.6;
}}

*, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}

body {{
  background: var(--bg);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: 14px;
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
}}

/* ── Profile switcher bar ── */
.profile-bar {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 24px;
  background: var(--sidebar);
  border-bottom: 1px solid var(--border);
  position: sticky;
  top: 0;
  z-index: 10;
  backdrop-filter: blur(12px);
}}
.profile-bar-title {{
  font-size: 18px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text);
}}
.profile-bar-right {{
  display: flex;
  align-items: center;
  gap: 12px;
}}
.profile-bar-right label {{
  font-size: 12px;
  color: var(--muted);
}}
.profile-bar select {{
  background: var(--surface);
  color: var(--text);
  border: 1px solid var(--border);
  padding: 6px 28px 6px 12px;
  border-radius: 6px;
  font-size: 13px;
  font-family: var(--font-ui);
  cursor: pointer;
  appearance: none;
  background-image: url("data:image/svg+xml,%3Csvg width='8' height='8' viewBox='0 0 24 24' fill='none' stroke='%23C0C0C0' stroke-width='2'%3E%3Cpolyline points='6 9 12 15 18 9'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 10px center;
}}
.profile-bar select:focus {{
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-bg);
}}
.profile-bar .gen-time {{
  font-size: 11px;
  color: var(--muted);
}}

/* ── Main content ── */
.main-view {{
  max-width: 960px;
  margin: 0 auto;
  padding: 24px 32px;
}}

/* ── System health ── */
.system-health-panel.insights-card {{
  display: flex;
  flex-direction: column;
  gap: 12px;
  color: var(--muted);
}}
.system-health-head {{
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}}
.system-health-sub {{
  font-size: 11px;
  color: var(--muted);
  margin-top: -4px;
}}
.system-health-status {{
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border-radius: 999px;
  padding: 3px 8px;
  font-size: 11px;
  font-weight: 700;
  border: 1px solid var(--border);
  color: var(--muted);
  background: var(--surface);
  white-space: nowrap;
}}
.system-health-metrics {{
  display: grid;
  grid-template-columns: repeat(3, minmax(120px, 1fr));
  gap: 10px;
  min-width: 0;
}}
.system-health-metric {{
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 11px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
}}
.system-health-label {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  line-height: 1;
  color: var(--muted);
}}
.system-health-value {{
  font-variant-numeric: tabular-nums;
  color: var(--text);
  font-weight: 650;
}}
.system-health-bar {{
  height: 5px;
  overflow: hidden;
  border-radius: 999px;
  background: color-mix(in srgb, var(--border) 70%, transparent);
  border: 1px solid color-mix(in srgb, var(--border) 75%, transparent);
}}
.system-health-bar-fill {{
  height: 100%;
  width: 0%;
  border-radius: inherit;
  background: linear-gradient(90deg, var(--accent), var(--accent-hover));
  transition: width .25s ease;
}}
.system-health-foot {{
  font-size: 11px;
  color: var(--muted);
  line-height: 1.45;
  opacity: .82;
}}

/* ── Card & grid ── */
.insights-card {{
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px;
  margin-bottom: 16px;
}}
.insights-card-title {{
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
  margin-bottom: 10px;
}}
.insights-grid {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}}
.insights-stat {{
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px;
}}
.insights-stat-value {{
  font-size: 22px;
  font-weight: 700;
  color: var(--text);
}}
.insights-stat-label {{
  font-size: 11px;
  color: var(--muted);
  margin-top: 4px;
}}
.insights-stat-icon {{
  color: var(--muted);
  margin-bottom: 8px;
}}
.insights-empty {{
  font-size: 12px;
  color: var(--muted);
  padding: 12px 0;
}}
.insights-row {{
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin-bottom: 16px;
}}

/* ── Token breakdown ── */
.insights-token-row {{
  display: flex;
  justify-content: space-between;
  padding: 4px 0;
  font-size: 12px;
  border-bottom: 1px solid var(--border-subtle);
}}
.insights-token-row:last-child {{ border-bottom: none; }}
.insights-token-label {{ color: var(--muted); }}
.insights-token-value {{ font-weight: 600; }}
.insights-token-total {{ font-weight: 700; border-top: 1px solid var(--border); padding-top: 8px; margin-top: 4px; }}

/* ── Table ── */
.insights-table {{ width: 100%; font-size: 12px; }}
.insights-table-head {{
  display: grid;
  grid-template-columns: 1fr 80px;
  padding: 4px 0;
  border-bottom: 1px solid var(--border);
  font-weight: 600;
  color: var(--muted);
  font-size: 11px;
}}
.insights-table-row {{
  display: grid;
  grid-template-columns: 1fr 80px;
  padding: 6px 0;
  border-bottom: 1px solid var(--border-subtle);
}}
.insights-model-table .insights-table-head,
.insights-model-table .insights-table-row {{
  grid-template-columns: minmax(80px, 1.4fr) 56px 64px 54px 64px 44px;
  gap: 8px;
  align-items: center;
}}
.insights-model-name {{
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 700;
  color: var(--text);
}}

/* ── 3-column table variants ── */
.insights-table-3col .insights-table-head,
.insights-table-3col .insights-table-row {{
  grid-template-columns: minmax(100px, 1.4fr) 80px 64px;
  gap: 8px;
  align-items: center;
}}
.insights-table-3col-wide .insights-table-head,
.insights-table-3col-wide .insights-table-row {{
  grid-template-columns: 120px 80px minmax(120px, 1fr);
  gap: 8px;
  align-items: center;
}}
.insights-model-cost, .insights-model-tokens {{
  font-variant-numeric: tabular-nums;
  font-weight: 700;
  color: var(--text);
}}
.insights-model-cache {{
  font-variant-numeric: tabular-nums;
  font-weight: 700;
  color: var(--text);
}}

/* ── Daily token bars ── */
.insights-daily-token-chart {{
  height: 180px;
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 1fr);
  gap: 4px;
  align-items: end;
  padding: 6px 0 2px;
  border-bottom: 1px solid var(--border);
  overflow: hidden;
  max-width: 100%;
}}
.insights-daily-bar {{
  min-width: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  gap: 4px;
}}
.insights-daily-stack {{
  height: 150px;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  background: var(--border-subtle);
  border-radius: 4px;
  overflow: hidden;
}}
.insights-daily-bar-input {{
  background: var(--accent);
  min-height: 0;
}}
.insights-daily-bar-output {{
  background: color-mix(in srgb, var(--accent) 55%, var(--text));
  min-height: 0;
}}
.insights-daily-bar span {{
  height: 14px;
  font-size: 9px;
  color: var(--muted);
  text-align: center;
  white-space: nowrap;
  overflow: hidden;
}}
.insights-daily-legend {{
  display: flex;
  gap: 12px;
  align-items: center;
  margin-top: 8px;
  font-size: 11px;
  color: var(--muted);
}}
.insights-daily-legend span {{
  display: inline-flex;
  align-items: center;
  gap: 5px;
}}
.insights-daily-legend i {{
  width: 8px;
  height: 8px;
  border-radius: 2px;
  display: inline-block;
}}
.insights-daily-legend-input {{ background: var(--accent); }}
.insights-daily-legend-output {{ background: color-mix(in srgb, var(--accent) 55%, var(--text)); }}

/* ── Activity bars ── */
.insights-bars {{
  display: flex;
  flex-direction: column;
  gap: 6px;
}}
.insights-bar-row {{
  display: grid;
  grid-template-columns: 40px 1fr 40px;
  align-items: center;
  gap: 8px;
}}
.insights-bar-label {{
  font-size: 11px;
  color: var(--muted);
  text-align: right;
}}
.insights-bar-track {{
  height: 16px;
  background: var(--border-subtle);
  border-radius: 4px;
  overflow: hidden;
}}
.insights-bar-fill {{
  height: 100%;
  background: var(--accent);
  border-radius: 4px;
  min-width: 2px;
  transition: width .3s;
}}
.insights-bar-fill.insights-bar-peak {{
  background: #f6ad55;
}}
.insights-bar-value {{
  font-size: 11px;
  color: var(--text);
}}

/* ── Footer ── */
.insights-footer {{
  text-align: center;
  color: var(--muted);
  font-size: 10px;
  margin-top: 12px;
  opacity: .6;
}}

/* ── Tooltip ── */
[title] {{ position: relative; }}

/* ── Responsive ── */
@media (max-width: 768px) {{
  .main-view {{ padding: 16px; }}
  .system-health-metrics {{ grid-template-columns: 1fr; }}
  .insights-row {{ grid-template-columns: 1fr; }}
  .profile-bar {{ padding: 10px 16px; flex-wrap: wrap; gap: 8px; }}
}}
</style>
</head>
<body>

<div class="profile-bar">
  <div class="profile-bar-title">Usage Analytics</div>
  <div class="profile-bar-right">
    <span class="gen-time">{days}-day report · {total['count']} sessions · {gen_time}</span>
    <label for="profileSwitch">Profile:</label>
    <select id="profileSwitch" onchange="switchProfile(this.value)">
{profile_opts}
    </select>
  </div>
</div>

<div class="main-view" id="mainInsights">
{sys_health_html}
{skill_html}
{stats_html}
{daily_html}
  <div class="insights-row insights-usage-grid">
{token_breakdown_html}
{models_html}
  </div>
{dow_html}
{hod_html}
{platforms_html}
{top_tools_html}
{notable_html}
  <div class="insights-footer">Showing data from the last {days} days</div>
</div>

<script>
// ── Profile data ──
const ALL_DATA = {json.dumps(all_totals, default=str)};
const PROFILE_DATA = {json.dumps(profile_json, default=str)};
const ALL_DATES = {json.dumps(all_dates, default=str)};

function fmtNum(n) {{
  if (n == null) return '0';
  n = parseInt(n);
  if (n >= 1000000) return (n/1000000).toFixed(1) + 'M';
  if (n >= 1000) return (n/1000).toFixed(1) + 'K';
  return String(n);
}}

function fmtCost(c) {{
  if (c == null || c === 0) return '$0.00';
  var v = parseFloat(c);
  if (v < 0.01) return '$' + v.toFixed(4);
  return '$' + v.toFixed(2);
}}

function fmtPct(v) {{
  if (v == null) return '—';
  return Math.round(v) + '%';
}}

function escHtml(s) {{
  var d = document.createElement('div');
  d.appendChild(document.createTextNode(s));
  return d.innerHTML;
}}

function rebuildStats(d) {{
  document.querySelector('[data-stat="sessions"]').textContent = d.count || 0;
  document.querySelector('[data-stat="messages"]').textContent = d.messages || 0;
  document.querySelector('[data-stat="tokens"]').textContent = fmtNum(d.total_tokens || 0);
  document.querySelector('[data-stat="cost"]').textContent = fmtCost(d.cost || 0);
}}

function rebuildTokenBreakdown(d) {{
  var card = document.getElementById('tokenBreakdownCard');
  if (!card) return;
  card.innerHTML =
    '<div class="insights-card-title">Token Breakdown</div>' +
    '<div class="insights-token-row"><span class="insights-token-label">Input</span><span class="insights-token-value">' + fmtNum(d.input_tokens) + '</span></div>' +
    '<div class="insights-token-row"><span class="insights-token-label">Output</span><span class="insights-token-value">' + fmtNum(d.output_tokens) + '</span></div>' +
    '<div class="insights-token-row"><span class="insights-token-label">Cache Read</span><span class="insights-token-value">' + fmtNum(d.cache_read_tokens) + '</span></div>' +
    '<div class="insights-token-row insights-token-total"><span class="insights-token-label">Total</span><span class="insights-token-value">' + fmtNum(d.total_tokens) + '</span></div>';
}}

function rebuildDailyChart(d) {{
  var card = document.getElementById('dailyChartCard');
  if (!card) return;
  var daily = d.daily || {{}};
  var maxTokens = 1;
  ALL_DATES.forEach(function(dt) {{
    if (daily[dt]) {{
      var t = (daily[dt].input_tokens || 0) + (daily[dt].output_tokens || 0);
      if (t > maxTokens) maxTokens = t;
    }}
  }});
  var bars = '';
  ALL_DATES.forEach(function(dt, i) {{
    var dd = daily[dt] || {{input_tokens:0, output_tokens:0, sessions:0, cost:0}};
    var inp = dd.input_tokens || 0;
    var out = dd.output_tokens || 0;
    var inpPct = maxTokens > 0 ? Math.round(inp / maxTokens * 1000) / 10 : 0;
    var outPct = maxTokens > 0 ? Math.round(out / maxTokens * 1000) / 10 : 0;
    var sessionsN = dd.sessions || 0;
    var cost = dd.cost || 0;
    var label = dt.substring(5);
    var isLast = (i === ALL_DATES.length - 1);
    var showLabel = (i % 5 === 0) || isLast;
    var dateLabel = showLabel ? label : '';
    var title;
    if (inp === 0 && out === 0) {{
      title = dt + ' · 0 Input · 0 Output · N/A · 0 Sessions';
    }} else {{
      var costStr = cost > 0 ? '$' + cost.toFixed(4) : 'N/A';
      title = dt + ' · ' + fmtNum(inp) + ' Input · ' + fmtNum(out) + ' Output · ' + costStr + ' · ' + sessionsN + ' Session' + (sessionsN !== 1 ? 's' : '');
    }}
    bars += '<div class="insights-daily-bar" title="' + title + '"><div class="insights-daily-stack" aria-label="' + title + '"><div class="insights-daily-bar-output" style="height:' + outPct + '%"></div><div class="insights-daily-bar-input" style="height:' + inpPct + '%"></div></div><span>' + dateLabel + '</span></div>';
  }});
  card.innerHTML =
    '<div class="insights-card-title">Daily Tokens</div>' +
    '<div class="insights-daily-token-chart">' + bars + '</div>' +
    '<div class="insights-daily-legend">' +
    '<span><i class="insights-daily-legend-input"></i>Input</span>' +
    '<span><i class="insights-daily-legend-output"></i>Output</span>' +
    '</div>';
}}

function rebuildModels(d) {{
  var card = document.getElementById('modelsCard');
  if (!card) return;
  var models = d.models || {{}};
  var sorted = Object.keys(models).sort(function(a, b) {{ return models[b].total_tokens - models[a].total_tokens; }});
  var rows = '';
  sorted.forEach(function(mname) {{
    var m = models[mname];
    var cacheStr = m.cache_read_tokens > 0 ? fmtPct(m.cache_pct) : '—';
    var mn = escHtml(mname);
    rows += '<div class="insights-table-row"><span class="insights-model-name" title="' + mn + '">' + mn + '</span><span>' + (m.sessions || 0) + '</span><span class="insights-model-tokens" title="' + mn + ' · ' + fmtNum(m.input_tokens) + ' Input · ' + fmtNum(m.output_tokens) + ' Output">' + fmtNum(m.total_tokens) + '</span><span class="insights-model-cache" title="Prompt-cache hit rate: ' + fmtNum(m.cache_read_tokens) + '">' + cacheStr + '</span><span class="insights-model-cost">' + fmtCost(m.cost) + '</span><span>' + (m.token_share || 0) + '%</span></div>';
  }});
  card.innerHTML =
    '<div class="insights-card-title">Models</div>' +
    '<div class="insights-table insights-model-table">' +
    '<div class="insights-table-head"><span>Model</span><span>Sessions</span><span>Tokens</span><span title="Prompt-cache hit rate">Cache</span><span>Cost</span><span>Share</span></div>' +
    rows +
    '</div>';
}}

function rebuildPlatforms(d) {{
  var card = document.getElementById('platformsCard');
  if (!card) return;
  var plist = d.platforms_list || [];
  var rows = '';
  plist.forEach(function(p) {{
    rows += '<div class="insights-table-row"><span class="insights-model-name">' + escHtml(p[0]) + '</span><span>' + p[1] + '</span></div>';
  }});
  card.innerHTML =
    '<div class="insights-card-title">Platforms</div>' +
    '<div class="insights-table">' +
    '<div class="insights-table-head"><span>Platform</span><span>Sessions</span></div>' +
    rows +
    '</div>';
}}

function rebuildTopTools(d) {{
  var card = document.getElementById('topToolsCard');
  if (!card) return;
  var tools = d.tools || {{}};
  var sorted = Object.keys(tools).sort(function(a, b) {{ return tools[b] - tools[a]; }});
  var total = 1;
  sorted.forEach(function(t) {{ total += tools[t]; }});
  var rows = '';
  sorted.slice(0, 20).forEach(function(tname) {{
    var count = tools[tname];
    var pct = Math.round(count / total * 1000) / 10;
    rows += '<div class="insights-table-row"><span class="insights-model-name" title="' + escHtml(tname) + '">' + escHtml(tname) + '</span><span>' + count + '</span><span>' + pct + '%</span></div>';
  }});
  if (!rows) rows = '<div class="insights-empty">No tool calls recorded</div>';
  card.innerHTML =
    '<div class="insights-card-title">Top Tools</div>' +
    '<div class="insights-table insights-table-3col">' +
    '<div class="insights-table-head"><span>Tool</span><span>Calls</span><span>Share</span></div>' +
    rows +
    '</div>';
}}

function rebuildNotable(d) {{
  var card = document.getElementById('notableCard');
  if (!card) return;
  var n = d.notable || {{}};
  if (!n.longest) {{
    card.innerHTML = '<div class="insights-card-title">Notable Sessions</div><div class="insights-empty">No sessions yet</div>';
    return;
  }}
  card.innerHTML =
    '<div class="insights-card-title">Notable Sessions</div>' +
    '<div class="insights-table insights-table-3col-wide">' +
    '<div class="insights-table-head"><span>Metric</span><span>Value</span><span>Session</span></div>' +
    '<div class="insights-table-row"><span style="color:var(--muted)">Longest session</span><span>' + n.longest.duration + '</span><span class="insights-model-name">' + escHtml(n.longest.id) + '…</span></div>' +
    '<div class="insights-table-row"><span style="color:var(--muted)">Most messages</span><span>' + n.most_messages.count + ' msgs</span><span class="insights-model-name">' + escHtml(n.most_messages.id) + '…</span></div>' +
    '<div class="insights-table-row"><span style="color:var(--muted)">Most tool calls</span><span>' + n.most_tools.count + ' calls</span><span class="insights-model-name">' + escHtml(n.most_tools.id) + '…</span></div>' +
    '<div class="insights-table-row"><span style="color:var(--muted)">Most tokens</span><span>' + fmtNum(n.most_tokens.count) + '</span><span class="insights-model-name">' + escHtml(n.most_tokens.id) + '…</span></div>' +
    '</div>';
}}

function rebuildDowActivity(d) {{
  var card = document.getElementById('dowCard');
  if (!card) return;
  var dow = d.dow_activity || {{}};
  var keys = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  var maxV = 1;
  keys.forEach(function(k) {{ if (dow[k] > maxV) maxV = dow[k]; }});
  var rows = '';
  keys.forEach(function(dk) {{
    var v = dow[dk] || 0;
    var w = maxV > 0 ? Math.round(v / maxV * 100) : 0;
    rows += '<div class="insights-bar-row"><span class="insights-bar-label">' + dk + '</span><div class="insights-bar-track"><div class="insights-bar-fill" style="width:' + w + '%"></div></div><span class="insights-bar-value">' + v + '</span></div>';
  }});
  card.innerHTML =
    '<div class="insights-card-title">Activity by Day</div>' +
    '<div class="insights-bars">' + rows + '</div>';
}}

function rebuildHodActivity(d) {{
  var card = document.getElementById('hodCard');
  if (!card) return;
  var hod = d.hod_activity || {{}};
  var maxV = 1, peakH = 0;
  for (var h = 0; h < 24; h++) {{
    if ((hod[h] || 0) > maxV) {{ maxV = hod[h] || 0; peakH = h; }}
  }}
  var rows = '';
  for (var h2 = 0; h2 < 24; h2++) {{
    var v = hod[h2] || 0;
    var w = maxV > 0 ? Math.round(v / maxV * 100) : 0;
    var peakClass = (v > 0 && h2 === peakH) ? ' insights-bar-peak' : '';
    rows += '<div class="insights-bar-row"><span class="insights-bar-label">' + (h2 < 10 ? '0' : '') + h2 + '</span><div class="insights-bar-track"><div class="insights-bar-fill' + peakClass + '" style="width:' + w + '%"></div></div><span class="insights-bar-value">' + v + '</span></div>';
  }});
  card.innerHTML =
    '<div class="insights-card-title">Activity by Hour <span style="font-weight:400;font-size:11px;color:var(--muted)">Peak: ' + peakH + ':00</span></div>' +
    '<div class="insights-bars">' + rows + '</div>';
}}

function rebuildSkillUsage(d) {{
  var card = document.getElementById('skillUsageCard');
  if (!card) return;
  var su = d.skill_usage || {{}};
  var sorted = Object.keys(su).sort(function(a, b) {{ return su[b] - su[a]; }});
  var total = 0;
  sorted.forEach(function(k) {{ total += su[k]; }});
  if (total === 0) {{
    card.innerHTML = '<div class="insights-card-title">Skill Usage</div><div class="insights-empty">No skill usage data yet</div><div style="font-size:11px;color:var(--muted);margin-top:4px">Skills will appear here once used in conversations.</div>';
    return;
  }}
  var rows = '';
  sorted.slice(0, 10).forEach(function(sname) {{
    var count = su[sname];
    var pct = Math.round(count / total * 100);
    rows += '<div class="insights-table-row"><span class="insights-model-name">' + escHtml(sname) + '</span><span>' + count + '</span><span>' + pct + '%</span></div>';
  }});
  card.innerHTML =
    '<div class="insights-card-title">Skill Usage</div>' +
    '<div class="insights-table skill-usage-table">' +
    '<div class="insights-table-head"><span>Skill</span><span>Uses</span><span>Share</span></div>' +
    rows +
    '</div>';
}}

function switchProfile(name) {{
  var d = (name === 'ALL') ? ALL_DATA : PROFILE_DATA[name];
  if (!d) return;
  rebuildStats(d);
  rebuildTokenBreakdown(d);
  rebuildDailyChart(d);
  rebuildModels(d);
  rebuildPlatforms(d);
  rebuildTopTools(d);
  rebuildNotable(d);
  rebuildDowActivity(d);
  rebuildHodActivity(d);
  rebuildSkillUsage(d);
}}
</script>
</body>
</html>"""

    return html


# ── Main ──────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Hermes Insights HTML Report Generator")
    parser.add_argument("--days", type=int, default=30, help="Days to analyze (default: 30)")
    parser.add_argument("--output", "-o", default=None, help="Output HTML file path")
    parser.add_argument("--gateway", default="http://localhost:8642", help="Gateway API base URL")
    parser.add_argument("--no-health", action="store_true", help="Skip system health check")
    args = parser.parse_args()

    print(f"Hermes Insights — {args.days}-day report", file=sys.stderr)
    print(f"Gateway: {args.gateway}", file=sys.stderr)

    t0 = time.time()

    # System health
    system_health = None
    if not args.no_health:
        print("  Checking system health ...", file=sys.stderr)
        system_health = get_system_health()
        if system_health:
            print(f"  CPU: {system_health['cpu_pct']}%  "
                  f"RAM: {system_health['ram_used_gb']}/{system_health['ram_total_gb']}GB  "
                  f"Disk: {system_health['disk_used_gb']}/{system_health['disk_total_gb']}GB",
                  file=sys.stderr)
        else:
            print("  System health unavailable", file=sys.stderr)

    # Fetch all profile data
    data = fetch_all_data(args.gateway, args.days)

    elapsed = time.time() - t0
    print(f"  {data['total']['count']} sessions, {data['total']['messages']} messages, "
          f"{fmt_num(data['total']['total_tokens'])} tokens ({elapsed:.1f}s)", file=sys.stderr)

    # Render
    html = render_html(data, system_health, args.days)

    out_path = args.output or f"hermes_insights_{datetime.date.today().isoformat()}.html"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Report saved to {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
