from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / "tools"
CACHE = ROOT / ".cache"
CONFIG = ROOT / "adbly_devices.json"
MANIFEST = TOOLS / "manifest.json"

WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
PROCESS_FLAGS = CREATE_NO_WINDOW if WINDOWS else 0

SCRCPY_API = "https://api.github.com/repos/Genymobile/scrcpy/releases/latest"
SCRCPY_LATEST = "https://github.com/Genymobile/scrcpy/releases/latest"
SCRCPY_SUMS = "https://github.com/Genymobile/scrcpy/releases/latest/download/SHA256SUMS.txt"
PLATFORM_URLS = {
    "Windows": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
    "Darwin": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
    "Linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
}


def exe_name(name: str) -> str:
    return name + ".exe" if WINDOWS else name


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def safe_name(text: str) -> str:
    value = re.sub(r"[^\w.\-]+", "_", text.strip(), flags=re.UNICODE).strip("_")
    return value or "device"


def normalize_endpoint(text: str, default_port: int = 5555) -> str:
    value = text.strip()
    if not value:
        raise ValueError("endpoint cannot be empty")
    if ":" in value:
        host, port = value.rsplit(":", 1)
        if port.isdigit():
            return f"{host}:{int(port)}"
    return f"{value}:{default_port}"


def run_command(
    cmd: list[str],
    timeout: float | None = 30,
    input_text: str | None = None,
    cwd: Path | None = None,
) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            creationflags=PROCESS_FLAGS,
        )
        out = (proc.stdout or "").replace("\r\n", "\n")
        err = (proc.stderr or "").replace("\r\n", "\n")
        return {"cmd": cmd, "code": proc.returncode, "out": out, "err": err, "ok": proc.returncode == 0}
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        err = exc.stderr or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        return {"cmd": cmd, "code": -1, "out": out, "err": err + "\nTimed out.", "ok": False}
    except FileNotFoundError:
        return {"cmd": cmd, "code": -1, "out": "", "err": f"Executable not found: {cmd[0]}", "ok": False}
    except OSError as exc:
        return {"cmd": cmd, "code": -1, "out": "", "err": str(exc), "ok": False}


def run_live(cmd: list[str], cwd: Path | None = None) -> int:
    print("\033[?25h", end="", flush=True)
    try:
        return subprocess.call(cmd, cwd=str(cwd) if cwd else None)
    except FileNotFoundError:
        print(f"Executable not found: {cmd[0]}")
        return -1
    except KeyboardInterrupt:
        return 130
    finally:
        print("\nPress Enter to return...", end="", flush=True)
        input()


def run_binary(cmd: list[str], destination: Path, timeout: float | None = 60) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=PROCESS_FLAGS,
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(proc.stdout)
        err = proc.stderr.decode("utf-8", "replace").replace("\r\n", "\n")
        return {"code": proc.returncode, "ok": proc.returncode == 0, "err": err, "path": destination}
    except Exception as exc:
        return {"code": -1, "ok": False, "err": str(exc), "path": destination}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def url_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "ADBLY/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", "replace")


def download_file(
    url: str,
    destination: Path,
    progress: Callable[[str, int, int], None] | None = None,
    label: str = "download",
) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(destination.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "ADBLY/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response, temp.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = response.read(1024 * 256)
            if not chunk:
                break
            handle.write(chunk)
            done += len(chunk)
            if progress:
                progress(label, done, total)
    if total and done != total:
        temp.unlink(missing_ok=True)
        raise RuntimeError(f"Incomplete download: {done}/{total}")
    os.replace(temp, destination)
    if progress:
        progress(label, done, done)
    return destination


def _safe_target(dest: Path, relative: Path) -> Path:
    target = (dest / relative).resolve()
    root = dest.resolve()
    if target != root and root not in target.parents:
        raise RuntimeError(f"Unsafe archive path: {relative}")
    return target


def extract_zip(archive: Path, dest: Path, prefix: str = "", flatten: bool = False) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            name = member.filename.replace("\\", "/").lstrip("/")
            if prefix and not name.startswith(prefix):
                continue
            relative = Path(name[len(prefix):] if prefix else name)
            if flatten and len(relative.parts) > 1:
                relative = Path(*relative.parts[1:])
            target = _safe_target(dest, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)


def extract_tar(archive: Path, dest: Path, flatten: bool = False) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            relative = Path(member.name.replace("\\", "/").lstrip("/"))
            if flatten and len(relative.parts) > 1:
                relative = Path(*relative.parts[1:])
            target = _safe_target(dest, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tf.extractfile(member)
            if source is None:
                continue
            with source, target.open("wb") as output:
                shutil.copyfileobj(source, output)


def local_adb_path() -> Path | None:
    candidate = TOOLS / "platform-tools" / exe_name("adb")
    return candidate if candidate.exists() else None


def local_scrcpy_path() -> Path | None:
    for directory in (TOOLS / "scrcpy", TOOLS / "scrcpy" / "bin"):
        candidate = directory / exe_name("scrcpy")
        if candidate.exists():
            return candidate
    return None


def system_tool(name: str) -> Path | None:
    found = shutil.which(name)
    return Path(found) if found else None


def resolve_tools() -> tuple[Path | None, Path | None]:
    return local_adb_path() or system_tool("adb"), local_scrcpy_path() or system_tool("scrcpy")


def install_adb(force: bool = False, progress: Callable[[str, int, int], None] | None = None) -> Path:
    local = local_adb_path()
    if local and not force:
        return local
    if not force and system_tool("adb"):
        return system_tool("adb")
    url = PLATFORM_URLS.get(platform.system(), PLATFORM_URLS["Linux"])
    archive = CACHE / Path(url).name
    download_file(url, archive, progress, "platform-tools")
    target = TOOLS / "platform-tools"
    if force and target.exists():
        shutil.rmtree(target, ignore_errors=True)
    extract_zip(archive, target, prefix="platform-tools/")
    installed = local_adb_path()
    if not installed:
        raise RuntimeError("platform-tools extracted but adb binary was not found")
    return installed


def _scrcpy_asset_name() -> tuple[str, str, bool]:
    machine = platform.machine().lower()
    if WINDOWS:
        if "arm" in machine or machine in ("aarch64", "arm64"):
            return "scrcpy-winarm64-", ".zip", True
        if machine in ("x86", "i386", "i686") or "32" in machine:
            return "scrcpy-win32-", ".zip", True
        return "scrcpy-win64-", ".zip", True
    if sys.platform == "darwin":
        prefix = "scrcpy-macos-aarch64-" if "arm" in machine or machine in ("aarch64", "arm64") else "scrcpy-macos-x86_64-"
        return prefix, ".tar.gz", False
    return "scrcpy-linux-x86_64-", ".tar.gz", False


def _latest_scrcpy_assets() -> list[dict[str, Any]]:
    try:
        data = json.loads(url_text(SCRCPY_API))
        return data.get("assets", [])
    except Exception:
        final_url = SCRCPY_LATEST
        try:
            request = urllib.request.Request(final_url, headers={"User-Agent": "ADBLY/1.0"})
            with urllib.request.urlopen(request, timeout=30) as response:
                final_url = response.geturl()
        except Exception:
            return []
        tag = final_url.rstrip("/").rsplit("/", 1)[-1]
        if not re.fullmatch(r"v?[\w.\-]+", tag):
            return []
        base = f"https://github.com/Genymobile/scrcpy/releases/download/{tag}/"
        try:
            names = re.findall(r"\b(scrcpy-[\w.\-]+?(?:\.zip|\.tar\.gz))\b", url_text(SCRCPY_SUMS))
        except Exception:
            names = []
        return [{"name": name, "browser_download_url": base + name} for name in names]


def install_scrcpy(force: bool = False, progress: Callable[[str, int, int], None] | None = None) -> Path:
    local = local_scrcpy_path()
    if local and not force:
        return local
    if not force and system_tool("scrcpy"):
        return system_tool("scrcpy")
    prefix, suffix, is_zip = _scrcpy_asset_name()
    assets = _latest_scrcpy_assets()
    candidates = [
        asset
        for asset in assets
        if asset.get("name", "").startswith(prefix) and asset.get("name", "").endswith(suffix)
    ]
    if not candidates:
        raise RuntimeError("Could not find a scrcpy release asset for this platform")
    asset = candidates[0]
    name = asset["name"]
    url = asset.get("browser_download_url") or asset.get("url")
    if not url:
        raise RuntimeError("Scrcpy release asset did not contain a download URL")
    archive = CACHE / name
    download_file(url, archive, progress, "scrcpy")
    try:
        sums = url_text(SCRCPY_SUMS)
        expected = ""
        for line in sums.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == name:
                expected = parts[0]
                break
        if expected and expected.lower() != sha256_file(archive).lower():
            archive.unlink(missing_ok=True)
            raise RuntimeError("Scrcpy checksum verification failed")
    except Exception as exc:
        if "checksum verification failed" in str(exc):
            raise
    target = TOOLS / "scrcpy"
    if force and target.exists():
        shutil.rmtree(target, ignore_errors=True)
    if is_zip:
        extract_zip(archive, target, flatten=True)
    else:
        extract_tar(archive, target, flatten=True)
    installed = local_scrcpy_path()
    if not installed:
        raise RuntimeError("scrcpy extracted but the binary was not found")
    return installed


def bootstrap(force: bool = False, progress: Callable[[str, int, int], None] | None = None) -> dict[str, Any]:
    TOOLS.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    messages: list[str] = []
    adb: Path | None = None
    scrcpy: Path | None = None
    try:
        adb = install_adb(force=force, progress=progress)
        messages.append(f"ADB ready: {adb}")
    except Exception as exc:
        messages.append(f"ADB setup failed: {exc}")
    try:
        scrcpy = install_scrcpy(force=force, progress=progress)
        messages.append(f"scrcpy ready: {scrcpy}")
    except Exception as exc:
        messages.append(f"scrcpy setup failed: {exc}")
    manifest = {
        "updated": now_iso(),
        "adb": str(adb) if adb else None,
        "scrcpy": str(scrcpy) if scrcpy else None,
    }
    try:
        MANIFEST.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    except OSError:
        pass
    return {"adb": adb, "scrcpy": scrcpy, "messages": messages}


@dataclass
class DeviceState:
    serial: str
    state: str
    model: str = ""
    product: str = ""
    device: str = ""
    transport_id: str = ""

    @property
    def usable(self) -> bool:
        return self.state == "device"

    @property
    def is_wireless(self) -> bool:
        return ":" in self.serial and not re.match(r"^[0-9a-fA-F]{8,}$", self.serial)


class Registry:
    def __init__(self, path: Path = CONFIG) -> None:
        self.path = path
        self.data: dict[str, Any] = self.load()

    def load(self) -> dict[str, Any]:
        default: dict[str, Any] = {"version": 1, "devices": {}, "active": None, "settings": {"auto_connect_wireless": True}}
        if not self.path.exists():
            return default
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                return default
            default.update(loaded)
            default.setdefault("devices", {})
            default.setdefault("settings", {})
            default["settings"].setdefault("auto_connect_wireless", True)
            return default
        except Exception:
            return default

    def save(self) -> None:
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)

    @property
    def devices(self) -> dict[str, Any]:
        return self.data["devices"]

    def entries(self) -> list[tuple[str, dict[str, Any]]]:
        return list(self.devices.items())

    def find_by_serial(self, serial: str) -> tuple[str, dict[str, Any]] | None:
        for name, entry in self.devices.items():
            if entry.get("serial") == serial:
                return name, entry
        return None

    def find_by_name(self, name: str) -> tuple[str, dict[str, Any]] | None:
        for key, entry in self.devices.items():
            if key.lower() == name.strip().lower() or str(entry.get("name", "")).lower() == name.strip().lower():
                return key, entry
        return None

    def _new_name(self, base: str) -> str:
        candidate = safe_name(base)
        if candidate not in self.devices:
            return candidate
        index = 2
        while f"{candidate}_{index}" in self.devices:
            index += 1
        return f"{candidate}_{index}"

    def upsert(self, state: DeviceState) -> str:
        found = self.find_by_serial(state.serial)
        if found:
            name, entry = found
        else:
            base = state.model or state.product or state.device or state.serial
            name = self._new_name(f"{base}_{state.serial[-6:]}" if re.match(r"^\w+$", state.serial) else base)
            entry = {"name": name, "serial": state.serial, "first_seen": now_iso(), "wireless": None}
            self.devices[name] = entry
        entry.update(
            {
                "name": name,
                "serial": state.serial,
                "model": state.model or entry.get("model", ""),
                "product": state.product or entry.get("product", ""),
                "device": state.device or entry.get("device", ""),
                "transport_id": state.transport_id or entry.get("transport_id", ""),
                "connection": "wireless" if state.is_wireless else "usb",
                "state": state.state,
                "connected": state.usable,
                "last_seen": now_iso(),
            }
        )
        self.save()
        return name

    def rename(self, old: str, new: str) -> str:
        clean = safe_name(new)
        if not clean:
            raise ValueError("Name cannot be empty")
        if clean.lower() != old.lower() and clean in self.devices:
            raise ValueError("That name is already used")
        entry = self.devices.pop(old)
        entry["name"] = clean
        self.devices[clean] = entry
        if self.data.get("active") == old:
            self.data["active"] = clean
        self.save()
        return clean

    def forget(self, name: str) -> None:
        self.devices.pop(name, None)
        if self.data.get("active") == name:
            self.data["active"] = None
        self.save()

    def set_active(self, name: str | None) -> None:
        self.data["active"] = name
        self.save()

    def set_wireless(self, serial: str, endpoint: str, label: str = "") -> None:
        found = self.find_by_serial(serial)
        if not found:
            return
        _, entry = found
        entry["wireless"] = {"endpoint": endpoint, "label": label, "saved": now_iso()}
        self.save()

    def wireless_entries(self) -> list[tuple[str, dict[str, Any]]]:
        return [(name, entry) for name, entry in self.devices.items() if (entry.get("wireless") or {}).get("endpoint")]

    def auto_connect(self) -> bool:
        return bool(self.data["settings"].get("auto_connect_wireless", True))

    def toggle_auto_connect(self) -> bool:
        value = not self.auto_connect()
        self.data["settings"]["auto_connect_wireless"] = value
        self.save()
        return value


class Adb:
    def __init__(self, executable: Path | None) -> None:
        self.executable = executable

    @property
    def available(self) -> bool:
        return self.executable is not None and Path(self.executable).exists()

    def command(self, args: Iterable[str], serial: str | None = None) -> list[str]:
        cmd = [str(self.executable or "adb")]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(args)
        return cmd

    def run(self, args: Iterable[str], serial: str | None = None, timeout: float | None = 30, input_text: str | None = None) -> dict[str, Any]:
        if not self.available:
            return {"cmd": [], "code": -1, "out": "", "err": "ADB is not installed", "ok": False}
        return run_command(self.command(args, serial), timeout=timeout, input_text=input_text)

    def live(self, args: Iterable[str], serial: str | None = None) -> int:
        if not self.available:
            print("ADB is not installed")
            return -1
        return run_live(self.command(args, serial))

    def start_server(self) -> dict[str, Any]:
        return self.run(["start-server"], timeout=20)

    def kill_server(self) -> dict[str, Any]:
        return self.run(["kill-server"], timeout=20)

    def devices(self) -> list[DeviceState]:
        result = self.run(["devices", "-l"], timeout=25)
        return parse_devices(result["out"])


def parse_devices(output: str) -> list[DeviceState]:
    states: list[DeviceState] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line or line.lower().startswith("list of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        fields: dict[str, str] = {}
        for token in parts[2:]:
            if ":" in token:
                key, value = token.split(":", 1)
                fields[key] = value
        states.append(
            DeviceState(
                serial=serial,
                state=state,
                model=fields.get("model", ""),
                product=fields.get("product", ""),
                device=fields.get("device", ""),
                transport_id=fields.get("transport_id", ""),
            )
        )
    return states


class DeviceManager:
    def __init__(self, adb: Adb, registry: Registry) -> None:
        self.adb = adb
        self.registry = registry
        self.devices: list[DeviceState] = []
        self.active_serial: str | None = None

    def refresh(self, auto_connect: bool = True) -> list[DeviceState]:
        self.adb.start_server()
        if auto_connect and self.registry.auto_connect():
            endpoints = [str((entry.get("wireless") or {}).get("endpoint")) for _, entry in self.registry.wireless_entries()]
            endpoints = [endpoint for endpoint in endpoints if endpoint and endpoint != "None"]
            if endpoints:
                with ThreadPoolExecutor(max_workers=8) as pool:
                    futures = [pool.submit(self.adb.run, ["connect", endpoint], None, 15) for endpoint in endpoints]
                    for future in as_completed(futures):
                        try:
                            future.result()
                        except Exception:
                            pass
        self.devices = self.adb.devices()
        for state in self.devices:
            self.registry.upsert(state)
        usable = {device.serial for device in self.devices if device.usable}
        previous = self.active_serial
        active_name = self.registry.data.get("active")
        if active_name:
            found = self.registry.find_by_name(str(active_name))
            if found and found[1].get("serial") in usable:
                self.active_serial = str(found[1]["serial"])
            else:
                self.active_serial = None
        if not self.active_serial and previous in usable:
            self.active_serial = previous
        if not self.active_serial and usable:
            self.active_serial = next(iter(usable))
        if not usable:
            self.active_serial = None
        if self.active_serial:
            found = self.registry.find_by_serial(self.active_serial)
            if found:
                self.registry.set_active(found[0])
        return self.devices

    def active(self) -> DeviceState | None:
        if not self.active_serial:
            return None
        for device in self.devices:
            if device.serial == self.active_serial:
                return device
        return None

    def active_name(self) -> str:
        device = self.active()
        if not device:
            return "NO DEVICE"
        found = self.registry.find_by_serial(device.serial)
        return found[0] if found else device.serial

    def set_active(self, serial: str) -> None:
        self.active_serial = serial
        found = self.registry.find_by_serial(serial)
        self.registry.set_active(found[0] if found else None)

    def usable_devices(self) -> list[DeviceState]:
        return [device for device in self.devices if device.usable]

    def connect_endpoint(self, endpoint: str) -> dict[str, Any]:
        result = self.adb.run(["connect", endpoint], timeout=20)
        if self._connected(result["out"]):
            self.refresh(auto_connect=False)
            state = next((item for item in self.devices if item.serial == endpoint), None)
            if state:
                name = self.registry.upsert(state)
                self.registry.set_wireless(state.serial, endpoint, name)
                self.set_active(state.serial)
        return result

    def pair(self, endpoint: str, code: str) -> dict[str, Any]:
        return self.adb.run(["pair", endpoint], timeout=40, input_text=code.strip() + "\n")

    def tcpip(self, serial: str, port: int) -> dict[str, Any]:
        return self.adb.run(["tcpip", str(port)], serial=serial, timeout=25)

    @staticmethod
    def _connected(output: str) -> bool:
        lowered = output.lower()
        return "connected to" in lowered or "already connected" in lowered


def device_ip(adb: Adb, serial: str) -> str:
    for args in (["shell", "ip", "-f", "inet", "addr", "show", "wlan0"], ["shell", "ifconfig", "wlan0"]):
        result = adb.run(args, serial=serial, timeout=15)
        for line in result["out"].splitlines():
            match = re.search(r"inet\s+(?:addr:)?(\d{1,3}(?:\.\d{1,3}){3})", line)
            if match and not match.group(1).startswith("127."):
                return match.group(1)
    return ""


def local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def scan_port(host: str, port: int, timeout: float = 0.25) -> str | None:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return host
    except OSError:
        return None


def scan_network(cidr: str, port: int, progress: Callable[[int, int], None] | None = None) -> list[str]:
    try:
        network = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise ValueError(f"Invalid network: {exc}") from exc
    hosts = [str(host) for host in network.hosts()]
    if len(hosts) > 4096:
        raise ValueError("network is too large; use /24 or smaller")
    found: list[str] = []
    done = 0
    with ThreadPoolExecutor(max_workers=96) as pool:
        futures = {pool.submit(scan_port, host, port): host for host in hosts}
        for future in as_completed(futures):
            done += 1
            try:
                if future.result():
                    found.append(futures[future])
            except Exception:
                pass
            if progress:
                progress(done, len(hosts))
    return sorted(found)


def adb_property(adb: Adb, serial: str, name: str) -> str:
    result = adb.run(["shell", "getprop", name], serial=serial, timeout=10)
    return result["out"].strip()


def enrich_device(adb: Adb, registry: Registry, serial: str) -> None:
    found = registry.find_by_serial(serial)
    if not found:
        return
    _, entry = found
    entry["brand"] = adb_property(adb, serial, "ro.product.brand")
    entry["model"] = adb_property(adb, serial, "ro.product.model") or entry.get("model", "")
    entry["android"] = adb_property(adb, serial, "ro.build.version.release")
    entry["sdk"] = adb_property(adb, serial, "ro.build.version.sdk")
    entry["serial_no"] = adb_property(adb, serial, "ro.serialno")
    entry["enriched"] = now_iso()
    registry.save()


def format_result(result: dict[str, Any]) -> str:
    lines = ["$ " + " ".join(str(part) for part in result.get("cmd", []))]
    out = result.get("out") or ""
    err = result.get("err") or ""
    lines.append(out.rstrip() or "(no stdout)")
    if err.strip():
        lines.append("")
        lines.append("--- stderr ---")
        lines.append(err.rstrip())
    lines.append("")
    lines.append(f"[exit {result.get('code', 0)}]")
    return "\n".join(lines)
