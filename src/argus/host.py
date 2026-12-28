"""Checks of the machine EOS runs on, each a small state machine.

A check has to be bad twice, or for as long as it asks for, before the owner is
told, and good again for a while before "已恢复" follows. A value that dances
around its limit, a service that restarts or a check that was taken out of the
configuration therefore says nothing. Every message tells what the finding
means and what can be done.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import ssl
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import SourceConfig
from .models import FeedFetchResult, Observation, SourceState
from .source_watch import DAY, HOUR, clock, duration


CALM_SECONDS = 600
# A service that is still starting after this is stuck, not restarting.
START_SECONDS = 600
# A finished or failed job of the system is no emergency and often heals itself.
FAILED_JOB_SECONDS = 1800
# Share of the last five minutes lost to waiting, in percent. All tests beside four
# replays of the news (load 4.4 on four processors) cost 0 for memory, 10 for the
# disk and 0 for this service.
MEMORY_STALL, DISK_STALL, OWN_STALL = 10.0, 60.0, 50.0
STALL_SECONDS = 600
RUNAWAY_SHARE, RUNAWAY_STEP, RUNAWAY_SECONDS = 0.9, 1800, 6 * HOUR
CERTIFICATE_DAYS = 14
FULL_WITHIN_DAYS = 7

# What the owner loses when one of these stops.
_KNOWN_UNITS = {
    "nginx.service": ("网页入口 nginx", "后台网页和通知里的链接都打不开，提醒照常推送。"),
    "ntfy.service": ("手机推送 ntfy", "手机收不到任何提醒，恢复后才会补发。"),
    "argus-admin.service": ("EOS 后台", "后台网页打不开，采集和提醒照常。"),
    "argus-backup.service": ("EOS 每日备份", "今天的数据没有备份成功。"),
    "ssh.service": ("远程登录 SSH", "暂时不能远程登录这台服务器。"),
    "alist.service": ("网盘 AList", "网盘网页打不开，文件本身不受影响。"),
}


def _child_environment() -> dict[str, str]:
    """Keep service-only systemd notification variables out of probes."""
    environment = os.environ.copy()
    environment.pop("NOTIFY_SOCKET", None)
    return environment


def _run(*command: str) -> str | None:
    """Output of a short local probe, None when it could not answer."""
    try:
        result = subprocess.run(
            list(command), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, check=False, timeout=5, env=_child_environment())
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


# --- one check ---------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Reading:
    """What a check sees now: ``bad``, ``ok``, ``near`` (better, but not yet good)
    or ``unknown``. Text is needed only for ``bad``."""

    state: str
    title: str = ""
    text: str = ""
    level: int = 0
    confirm: int = 60
    calm: int = CALM_SECONDS
    priority: int = 3
    basis: str = ""


OK, NEAR, UNKNOWN = Reading("ok"), Reading("near"), Reading("unknown")


def advance(memory: Mapping[str, Any] | None, reading: Reading, now: int) -> tuple[dict[str, Any] | None, str | None]:
    """Next memory of a check and what to tell: ``failure``, ``recovery`` or nothing."""
    told = int(memory.get("told", 0)) if memory else 0
    if reading.state == "bad":
        if memory is None or (not told and memory.get("basis", "") != reading.basis):
            memory = {"since": now, "count": 0, "told": 0, "basis": reading.basis}
        state = {**memory, "count": min(9, int(memory.get("count", 0)) + 1), "ok_since": None}
        ripe = now - int(state["since"]) >= reading.confirm and (state["count"] >= 2 or reading.confirm == 0)
        if (not told and ripe) or (told and reading.level + 1 > told):
            return {**state, "told": reading.level + 1, "title": reading.title, "calm": reading.calm}, "failure"
        return state, None
    if not told:
        return None, None
    assert memory is not None
    if reading.state != "ok":
        return {**memory, "ok_since": None if reading.state == "near" else memory.get("ok_since")}, None
    good = memory.get("ok_since") or now
    if now - int(good) < int(memory.get("calm", CALM_SECONDS)):
        return {**memory, "ok_since": good}, None
    return None, "recovery"


# --- probes ---------------------------------------------------------------------------
def _mem_percent() -> float | None:
    values: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, _, value = line.partition(":")
            if value.strip().endswith(" kB"):
                values[key] = int(value.strip()[:-3])
    except (OSError, ValueError):
        return None
    total = values.get("MemTotal")
    available = values.get("MemAvailable")
    if not total or available is None:
        return None
    return max(0.0, min(100.0, (total - available) / total * 100.0))


def _stalled(resource: str, kind: str, group: Path | None = None) -> float | None:
    """Percent of the last five minutes that ``some`` or all programs waited."""
    path = Path("/proc/pressure") / resource if group is None else group / f"{resource}.pressure"
    try:
        found = re.search(rf"^{kind} .*?avg300=([\d.]+)", path.read_text(encoding="ascii"), re.MULTILINE)
    except (OSError, ValueError):
        return None
    return None if found is None else float(found[1])


def _own_group() -> Path:
    """Where the kernel keeps the figures of this very service."""
    try:
        line = next(line for line in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines() if line.startswith("0::"))
    except (OSError, StopIteration):
        return Path("/nonexistent")
    return Path("/sys/fs/cgroup") / line[3:].strip().lstrip("/")


def _service_seconds() -> dict[str, float] | None:
    """Processor time each background service has used since it started."""
    used: dict[str, float] = {}
    try:
        for group in Path("/sys/fs/cgroup/system.slice").glob("*.service"):
            # Whatever runs below the login service was started by a person.
            if group.name == "ssh.service":
                continue
            found = re.search(r"^usage_usec (\d+)", (group / "cpu.stat").read_text(encoding="ascii"), re.MULTILINE)
            if found is not None:
                used[group.name] = int(found[1]) / 1e6
    except OSError:
        return used or None
    return used or None


_UNIT_FIELDS = "LoadState,ActiveState,SubState,Type,Result,TriggeredBy,Description"


def _show_units(units: Sequence[str]) -> dict[str, dict[str, str]]:
    """Properties of several units from one call; answers come in the order asked."""
    if not units:
        return {}
    output = _run("/usr/bin/systemctl", "show", f"--property={_UNIT_FIELDS}", "--", *units)
    blocks = [dict(line.split("=", 1) for line in block.splitlines() if "=" in line) for block in (output or "").strip().split("\n\n") if block.strip()]
    return dict(zip(units, blocks)) if len(blocks) == len(units) else {}


def _failed_units() -> list[str] | None:
    output = _run("/usr/bin/systemctl", "list-units", "--state=failed", "--all", "--plain", "--no-legend", "--no-pager", "--full")
    if output is None:
        return None
    found = (re.search(r"[\w@.:\\-]+\.(?:service|timer|mount|socket|path|swap|automount)\b", line) for line in output.splitlines())
    # Transient units belong to a single command somebody typed.
    return [match[0] for match in found if match and not match[0].startswith(("run-", "session-", "user@"))]


def _unit_label(unit: str, description: str = "") -> tuple[str, str]:
    known = _KNOWN_UNITS.get(unit)
    return known or (description or unit.removesuffix(".service"), "依赖它的功能现在用不了。")


def unit_readings(units: Sequence[str]) -> dict[str, Reading]:
    shown = _show_units(units)
    triggers = sorted({name for item in shown.values() if item.get("ActiveState") == "inactive" for name in item.get("TriggeredBy", "").split()})
    waiting = {name for name, item in _show_units(triggers).items()
               if item.get("ActiveState") == "active" and item.get("SubState") in {"listening", "waiting", "running"}} if triggers else set()
    return {unit: _unit_reading(unit, shown.get(unit), waiting) for unit in units}


def _unit_reading(unit: str, item: Mapping[str, str] | None, waiting: set[str]) -> Reading:
    if not item or "ActiveState" not in item:
        return UNKNOWN
    active = item["ActiveState"]
    label, effect = _unit_label(unit, item.get("Description", ""))
    restart = f"可以在服务器上运行 sudo systemctl restart {unit} 试着重启；如果很快又停，就是它自己出了错。"
    if item.get("LoadState") == "not-found":
        return Reading("bad", f"服务器上找不到 {label}", f"系统里没有 {unit}，可能已经卸载。如果不再需要，请在后台“来源”里的服务器检查中去掉它。", confirm=300)
    if active == "failed":
        return Reading("bad", f"{label}出错停止了", f"{effect}\n\n{restart}", priority=4)
    # A finished one-shot job is meant to be inactive; so is a service whose
    # socket or timer stands by for it.
    if active in {"active", "reloading"} or item.get("Type") == "oneshot" or waiting & set(item.get("TriggeredBy", "").split()):
        return OK
    if active in {"activating", "deactivating"}:
        return Reading("bad", f"{label}一直启动不起来", f"{effect}\n\n它反复启动了 {START_SECONDS // 60} 分钟还没成功。{restart}", confirm=START_SECONDS, priority=4)
    return Reading("bad", f"{label}没有在运行", f"{effect}\n\n如果是你自己停的，可以不管，或在后台把它从服务器检查里去掉。否则{restart}", confirm=120, priority=4)


def _listen_ports() -> set[tuple[str, str, int]] | None:
    """Return protocol, local address and port for listening TCP/UDP sockets."""
    try:
        result = subprocess.run(
            ["/usr/bin/ss", "-H", "-lntu"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            timeout=3,
            env=_child_environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    sockets: set[tuple[str, str, int]] = set()
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        protocol = fields[0].lower()
        endpoint = fields[4]
        if endpoint.startswith("[") and "]:" in endpoint:
            address, raw_port = endpoint[1:].rsplit("]:", 1)
        else:
            address, separator, raw_port = endpoint.rpartition(":")
            if not separator:
                continue
        if raw_port.isdigit():
            sockets.add((protocol, address or "*", int(raw_port)))
    return sockets


def _family(address: str) -> str:
    if address == "*":
        return "any"
    return "ipv6" if ":" in address else "ipv4"


def port_spec(value: Any) -> tuple[str, str, int] | None:
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65535:
        return "any", "any", value
    if not isinstance(value, str):
        return None
    pieces = value.lower().split(":")
    if len(pieces) == 2 and pieces[1].isdigit():
        protocol, family, port = pieces[0], "any", int(pieces[1])
    elif len(pieces) == 3 and pieces[2].isdigit():
        protocol, family, port = pieces[0], pieces[1], int(pieces[2])
    else:
        return None
    if protocol not in {"tcp", "udp", "any"} or family not in {"ipv4", "ipv6", "any"}:
        return None
    return (protocol, family, port) if 1 <= port <= 65535 else None


def _matches(spec: tuple[str, str, int], socket: tuple[str, str, int]) -> bool:
    protocol, family, port = spec
    actual_protocol, address, actual_port = socket
    return (
        port == actual_port
        and protocol in {"any", actual_protocol}
        and family in {"any", _family(address)}
    )


def _size(value: float) -> str:
    return f"{value / 1e9:.0f} GB" if value >= 1e10 else f"{value / 1e9:.1f} GB"


def _place(path: str) -> str:
    return "系统盘" if path == "/" else f"{path} 所在的盘"


def _full_in_days(samples: Sequence[Sequence[int]], now: int, used: int, free: int) -> tuple[float, float] | None:
    """Days until the disk is full at the pace of the last week, and that pace."""
    week = [item for item in samples if now - 8 * DAY <= item[0] <= now - 3 * DAY]
    if not week or used <= samples[-1][1]:
        return None  # too little history, or it stopped growing
    pace = (used - week[0][1]) / ((now - week[0][0]) / DAY)
    return (free / pace, pace) if pace > 0 else None


def _certificate_expiry(address: str) -> int | None:
    """End of validity of the certificate a browser would get, None if unknown."""
    host, _, port = address.partition(":")
    context = ssl.create_default_context()
    # The router may not lead back into its own network, so ask this machine first.
    for target in ("127.0.0.1", host):
        try:
            with socket.create_connection((target, int(port or 443)), 5) as plain, context.wrap_socket(plain, server_hostname=host) as secure:
                certificate = secure.getpeercert() or {}
            return int(ssl.cert_time_to_seconds(str(certificate["notAfter"])))
        except ssl.SSLCertVerificationError as exc:
            if exc.verify_code == 10:  # expired
                return 0
        except (OSError, ValueError, KeyError):
            continue
    return None


class HostHealthCollector:
    """Low-frequency local checks; an unknown answer never means recovered."""

    def __init__(self, config: SourceConfig) -> None:
        self.config = config
        settings = config.settings or {}
        self.paths = tuple(str(path) for path in settings.get("paths", ["/"]))
        self.units = tuple(str(unit) for unit in settings.get("units", []))
        self.disk_threshold = float(settings.get("disk_used_percent", 90.0))
        self.inode_threshold = float(settings.get("inode_used_percent", 90.0))
        self.memory_threshold = float(settings.get("memory_used_percent", 90.0))
        self.port_allowlist = tuple(spec for value in settings.get("allowed_listen_ports", []) if (spec := port_spec(value)) is not None)
        self.required_ports = tuple(spec for value in settings.get("required_listen_ports", []) if (spec := port_spec(value)) is not None)
        self.watch_failed_units = settings.get("watch_failed_units") is True
        # The daily backup leaves its last success here, see scripts/operations.
        self.backup_file = str(settings.get("backup_status_file", ""))
        self.backup_max_age = int(float(settings.get("backup_max_age_hours", 36)) * HOUR)
        self.certificate = str(settings.get("certificate_host", ""))

    # --- readings -----------------------------------------------------------------
    def _disk(self, path: str, samples: list[list[int]], now: int) -> dict[str, Reading]:
        try:
            usage = shutil.disk_usage(path)
            stat = os.statvfs(path)
        except OSError:
            return {f"path:{path}": Reading("bad", f"{_place(path)}读不到", "这个目录打不开，可能是盘掉线了，或路径已改名。请在服务器上确认它还在。", priority=4),
                    f"disk:{path}": UNKNOWN, f"inode:{path}": UNKNOWN, f"trend:{path}": UNKNOWN}
        used = usage.used / usage.total * 100.0 if usage.total else 0.0
        advice = "写满后 EOS 会停止工作，新闻和提醒都会中断。请删掉不用的大文件，或看看是哪个目录在变大。"
        level = sum(used >= limit for limit in (95.0, 98.0) if limit > self.disk_threshold)
        readings = {f"path:{path}": OK, f"disk:{path}": (
            Reading("bad", f"{_place(path)}快满了：已用 {used:.0f}%", f"只剩 {_size(usage.free)}。{advice}", level=level, priority=3 + level)
            if used >= self.disk_threshold else NEAR if used >= self.disk_threshold - 3 else OK)}
        inode = (stat.f_files - stat.f_favail) / stat.f_files * 100.0 if stat.f_files else 0.0
        readings[f"inode:{path}"] = (
            Reading("bad", f"{_place(path)}上的文件太多了", f"能存放的文件个数已用 {inode:.0f}%，用完后即使还有空间也写不进新文件。请清理有大量小文件的目录。", priority=4)
            if inode >= self.inode_threshold else NEAR if inode >= self.inode_threshold - 3 else OK)
        forecast = _full_in_days(samples, now, usage.used, usage.free) if samples and used < self.disk_threshold else None
        readings[f"trend:{path}"] = OK if forecast is None or forecast[0] >= FULL_WITHIN_DAYS + 3 else NEAR if forecast[0] >= FULL_WITHIN_DAYS else Reading(
            "bad", f"{_place(path)}约 {max(1, round(forecast[0]))} 天后写满",
            f"最近几天每天多用 {_size(forecast[1])}，现在还剩 {_size(usage.free)}。{advice}", confirm=HOUR, calm=DAY)
        if not samples or now - samples[-1][0] >= DAY:
            samples.append([now, usage.used])
            del samples[:-10]
        return readings

    def _slowed(self) -> Reading:
        """A busy machine is a machine in use; the load alone is never reported.

        The kernel knows how much of the last five minutes programs lost waiting
        for memory, the disk or a processor. Only a long wait of everybody, or of
        EOS itself, means that messages may come late.
        """
        memory, disk = _stalled("memory", "full"), _stalled("io", "full")
        own = _stalled("cpu", "some", _own_group())
        if memory is None and disk is None and own is None:
            return UNKNOWN
        shares = ((memory or 0.0) / MEMORY_STALL, (disk or 0.0) / DISK_STALL, (own or 0.0) / OWN_STALL)
        worst = max(shares)
        if worst < 1:
            return NEAR if worst >= 0.5 else OK
        why, advice = (
            (f"内存不够，程序有 {memory:.0f}% 的时间停下来等内存", "请关掉占内存最多的程序，不然系统可能会强行关掉一些程序，包括 EOS。"),
            (f"硬盘跟不上，程序有 {disk:.0f}% 的时间在等读写", "可能有程序在大量读写，也可能是硬盘出了毛病。如果你没有在拷贝大量文件，请留意硬盘。"),
            (f"EOS 有 {own:.0f}% 的时间排不上处理器", "别的程序把处理器占满了。等它跑完会自己恢复；要是不想等，可以先停掉它。"),
        )[shares.index(worst)]
        return Reading("bad", "服务器卡住了，提醒可能会晚到", f"{why}。{advice}", confirm=STALL_SECONDS, priority=4 if worst == shares[0] else 3)

    def _runaway(self, samples: dict[str, Any], told: Sequence[str], now: int) -> dict[str, Reading]:
        """A background service that keeps a whole processor for hours is stuck
        more often than busy. What the owner starts in a terminal is not looked at."""
        busy: dict[str, int] = samples.setdefault("busy", {})
        compared = False
        elapsed = now - samples["at"] if type(samples.get("at")) is int else -1
        if not 0 <= elapsed < RUNAWAY_STEP:
            used = _service_seconds()
            if used is None:
                return dict.fromkeys(told, UNKNOWN)
            # After a pause of EOS nobody knows whether the service was busy all along.
            before = samples.get("spent", {}) if 0 < elapsed < 3 * RUNAWAY_STEP else {}
            working = [unit for unit in used if unit in before and used[unit] - before[unit] >= RUNAWAY_SHARE * elapsed]
            busy = {unit: busy.get(unit, now - elapsed) for unit in sorted(working)}
            compared = bool(before)
            samples.update(at=now, spent={unit: round(seconds) for unit, seconds in used.items()}, busy=busy)
        readings: dict[str, Reading] = {}
        for unit, since in busy.items():
            if now - since >= RUNAWAY_SECONDS:
                name = _unit_label(unit, _show_units([unit]).get(unit, {}).get("Description", ""))[0]
                readings[f"busy:{unit}"] = Reading(
                    "bad", f"后台程序一直占满处理器：{name}", f"{unit} 已经连续 {duration(now - since)}占满一个处理器核心，可能卡住了。"
                    f"如果它本来就该忙这么久，不用管；不然可以在服务器上运行 sudo systemctl restart {unit}。", confirm=0, priority=2)
        # Over is only what was compared and found calm; after a pause the count begins anew.
        for key in told:
            readings.setdefault(key, NEAR if key.removeprefix("busy:") in busy else OK if compared else UNKNOWN)
        return readings

    def _memory(self) -> Reading:
        used = _mem_percent()
        if used is None:
            return UNKNOWN
        if used < self.memory_threshold:
            return NEAR if used >= self.memory_threshold - 5 else OK
        return Reading("bad", f"服务器内存快用完了：已用 {used:.0f}%", "用完时系统会强行关掉一些程序，可能包括 EOS。请关掉不用的程序，或重启占内存最多的服务。", confirm=600)

    def _backup(self, now: int) -> Reading:
        advice = "这之后的新数据没有备份，硬盘坏了就找不回来。请在服务器上手动运行一次 sudo systemctl start argus-backup，看它报什么错；常见原因是磁盘空间不够。"
        try:
            verified = int(json.loads(Path(self.backup_file).read_text(encoding="utf-8"))["verified_at"])
        except (OSError, ValueError, KeyError, TypeError):
            # Not written yet, or never: only time tells.
            return Reading("bad", "EOS 很久没有成功备份", f"超过 {duration(self.backup_max_age)}没有看到一次成功的备份。{advice}", confirm=self.backup_max_age, basis="missing")
        if now - verified <= self.backup_max_age:
            return OK
        return Reading("bad", f"EOS 已 {duration(now - verified)}没有成功备份", f"最近一次成功是 {clock(verified)}。{advice}")

    def _certificate(self, known: list[int], now: int) -> tuple[Reading, list[int]]:
        """Ask for the certificate a few times a day; ``known`` is [asked at, valid until]."""
        if len(known) != 2 or not 0 <= now - known[0] < 6 * HOUR:
            expires = _certificate_expiry(self.certificate)
            if expires is None:
                return UNKNOWN, []
            known = [now, expires]
        left = known[1] - now
        if left >= CERTIFICATE_DAYS * DAY:
            return OK, known
        advice = "过期后手机和电脑都会拒绝打开后台，通知里的链接也点不开。证书本该自动续期，多半是续期没成功，请在服务器上运行 sudo certbot renew 看它报什么错。"
        if left <= 0:
            return Reading("bad", "后台网页的证书已经过期", advice, level=2, priority=4), known
        return Reading("bad", f"后台网页的证书 {max(1, left // DAY)} 天后过期", advice, level=int(left < 3 * DAY), priority=4 if left < 3 * DAY else 3), known

    def _ports(self) -> dict[str, Reading] | None:
        listening = _listen_ports()
        if listening is None:
            return None
        readings: dict[str, Reading] = {}
        for protocol, address, port in sorted(listening):
            if self.port_allowlist and not any(_matches(spec, (protocol, address, port)) for spec in self.port_allowlist):
                readings[f"listen:{protocol}:{_family(address)}:{address}:{port}"] = Reading(
                    "bad", f"有程序新开了端口 {port}", f"{protocol.upper()} {address}:{port} 不在你允许的名单里。如果是你刚装的程序，把它加进名单；如果不认识，请查查是谁开的。")
        for protocol, family, port in self.required_ports:
            readings[f"listen:missing:{protocol}:{family}:{port}"] = OK if any(_matches((protocol, family, port), item) for item in listening) else Reading(
                "bad", f"端口 {port} 没有程序在用", f"你要求 {protocol.upper()} {port} 一直开着，现在连不上，使用它的服务可能停了。", confirm=120, priority=4)
        return readings

    # --- one round -----------------------------------------------------------------------
    def fetch(self, state: SourceState) -> FeedFetchResult:
        moment = datetime.now(UTC)
        now = int(moment.timestamp())
        previous = self._remembered(state, now)
        memories: dict[str, dict[str, Any]] = previous["checks"]
        disks: dict[str, list[list[int]]] = {path: list(previous["disks"].get(path, [])) for path in self.paths}
        readings: dict[str, Reading] = {}
        for path in self.paths:
            readings.update(self._disk(path, disks[path], now))
        readings["memory"] = self._memory()
        readings["slowed"] = self._slowed()
        busy = dict(previous["busy"])
        readings.update(self._runaway(busy, [key for key in memories if key.startswith("busy:")], now))
        readings.update({f"unit:{unit}": reading for unit, reading in unit_readings(self.units).items()})
        if self.port_allowlist or self.required_ports:
            ports = self._ports()
            readings.update(ports if ports is not None else {"listen:": UNKNOWN})
            # A port nobody holds any more is not listed; one whose check was
            # removed from the configuration must not be reported as recovered.
            for key in memories:
                if key.startswith("listen:") and key not in readings and (ports is None or (self.port_allowlist and not key.startswith("listen:missing:"))):
                    readings[key] = UNKNOWN if ports is None else OK
        if self.backup_file:
            readings["backup"] = self._backup(now)
        certificate: list[int] = []
        if self.certificate:
            readings["certificate"], certificate = self._certificate(previous["certificate"], now)

        observations: list[Observation] = []
        remembered: dict[str, dict[str, Any]] = {}
        for key, reading in readings.items():
            memory, news = advance(memories.get(key), reading, now)
            if memory is not None:
                remembered[key] = memory
            if news is not None:
                observations.append(self._report(key, reading, memory or memories[key], news, moment))
        if self.watch_failed_units:
            remembered.update(self._failed_jobs(memories, observations, moment))
        progress = {"at": now, "checks": remembered, "disks": disks, "certificate": certificate, "busy": busy}
        return FeedFetchResult(
            tuple(observations),
            None,
            None,
            not_modified=not observations,
            cursor=json.dumps(progress, ensure_ascii=False, sort_keys=True),
            warnings=tuple(sorted(f"unknown:{key}" for key, reading in readings.items() if reading.state == "unknown")),
        )

    def _remembered(self, state: SourceState, now: int) -> dict[str, Any]:
        """Memory of the last round; what was only suspected counts from anew after
        a gap, a failed round or a changed clock."""
        try:
            data = json.loads(state.cursor or "{}")
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        checks: dict[str, Any] = data["checks"] if isinstance(data.get("checks"), dict) else {}
        if isinstance(data.get("active"), list):
            # Written before schema 34: these were told under a fixed incident.
            since = data.get("updated_at") if type(data.get("updated_at")) is int else now
            checks = {str(key): {"since": since, "count": 2, "told": 1, "title": "", "incident": f"host:{key}"} for key in data["active"]}
        last = data.get("at") if type(data.get("at")) is int else None
        broken = (state.consecutive_failures > 0 or last is None
                  or not 0 <= now - last <= max(3 * self.config.poll_interval_seconds, self.config.request_timeout_seconds))
        checks = {key: value for key, value in checks.items() if isinstance(value, dict) and type(value.get("since")) is int
                  and (value.get("told") or not broken)}
        # Told by a version that took a high load for a problem: ends like any other.
        load = checks.pop("load", None)
        if load is not None and load.get("told") and "slowed" not in checks:
            checks["slowed"] = {**load, "incident": load.get("incident") or f"host:load:{load['since']}"}
        return {"checks": checks, "busy": data["busy"] if isinstance(data.get("busy"), dict) and all(isinstance(data["busy"].get(key), dict) for key in ("busy", "spent")) else {},
                "disks": data["disks"] if isinstance(data.get("disks"), dict) else {},
                "certificate": data["certificate"] if isinstance(data.get("certificate"), list) else []}

    def _failed_jobs(self, memories: Mapping[str, dict[str, Any]], observations: list[Observation], moment: datetime) -> dict[str, dict[str, Any]]:
        """Any other unit systemd calls failed: one message for all, none when they are gone."""
        now = int(moment.timestamp())
        remembered = {key: value for key, value in memories.items() if key.startswith("failed:")}
        failed = _failed_units()
        if failed is None:
            return remembered
        fresh: list[str] = []
        result: dict[str, dict[str, Any]] = {}
        for unit in failed:
            if unit in self.units:
                continue
            memory, news = advance(remembered.get(f"failed:{unit}"), Reading("bad", confirm=FAILED_JOB_SECONDS), now)
            assert memory is not None
            result[f"failed:{unit}"] = memory
            if news == "failure":
                fresh.append(unit)
        if fresh:
            shown = _show_units(fresh)
            names = [_unit_label(unit, shown.get(unit, {}).get("Description", ""))[0] for unit in fresh]
            effect = "\n".join(_KNOWN_UNITS[unit][1] for unit in fresh if unit in _KNOWN_UNITS)
            reading = Reading("bad", f"后台任务失败：{names[0]}" if len(fresh) == 1 else f"{len(fresh)} 个后台任务失败",
                              "\n".join([*(f"· {name}（{unit}）" for name, unit in zip(names, fresh)), ""]) + (
                                  effect or "这些是系统或其他程序的任务，EOS 本身照常工作。") + "\n\n在服务器上运行 systemctl --failed 能看到详情；修好之前不会重复提醒。")
            observations.append(self._report("failed:" + ",".join(fresh), reading, {"since": now, "told": 1}, "event", moment))
        return result

    def _report(self, key: str, reading: Reading, memory: Mapping[str, Any], news: str, moment: datetime) -> Observation:
        now, since = int(moment.timestamp()), int(memory["since"])
        attributes: dict[str, Any] = {
            "section": self.config.section, "check": key, "live_state": True, "stateful": news != "event",
            # One incident for each episode: a relapse is a new one and cannot be
            # mistaken for a repetition of the last.
            "incident_key": memory.get("incident") or f"host:{key}:{since}",
        }
        if news == "recovery":
            attributes.update(recovery=True, notification_priority=2)
            title = f"问题已解除：{memory.get('title') or key.partition(':')[2] or key}"
            text = f"从 {clock(since)} 起的问题已经消失，持续了 {duration(now - since)}。"
        else:
            attributes["notification_priority"] = reading.priority
            title, text = reading.title, f"{reading.text}\n\n从 {clock(since)} 开始。"
        return Observation(
            source_id=self.config.id, publisher=self.config.publisher, dedupe_scope=self.config.dedupe_scope,
            external_id=f"{key[:400]}:{news}:{now}", published_at=moment, title=title, summary=text, url="", attributes=attributes)
