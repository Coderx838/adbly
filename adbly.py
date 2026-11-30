from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import adbly_core as core
import adbly_ui as ui
from adbly_core import Adb, DeviceManager, DeviceState, Registry, format_result


class App:
    def __init__(self, force_install: bool = False) -> None:
        self.ui = ui.UI()
        self.force_install = force_install
        self.registry = Registry()
        self.adb_path, self.scrcpy_path = core.resolve_tools()
        self.adb = Adb(self.adb_path)
        self.manager = DeviceManager(self.adb, self.registry)
        self.mirrors: dict[str, dict[str, object]] = {}
        self.boot_lines: list[str] = []

    def status(self, mode: str = "IDLE") -> str:
        count = len(self.manager.usable_devices())
        adb_state = "LOCAL" if self.adb_path and core.ROOT in Path(self.adb_path).parents else "PATH" if self.adb_path else "MISSING"
        return self.ui.status(self.manager.active_name(), f"{mode} • {count} ONLINE", f"ADB:{adb_state}")

    def boot_progress(self, label: str, done: int, total: int) -> None:
        line = f"{label:<14} {core_progress(done, total)}"
        if self.boot_lines and self.boot_lines[-1].startswith(label):
            self.boot_lines[-1] = line
        else:
            self.boot_lines.append(line)
        self.ui.boot(self.boot_lines)

    def boot_message(self, message: str) -> None:
        self.boot_lines.append(message)
        self.ui.boot(self.boot_lines)

    def run(self) -> None:
        self.boot_message("Checking contained tools folder...")
        tools = core.bootstrap(force=self.force_install, progress=self.boot_progress)
        self.adb_path = tools["adb"]
        self.scrcpy_path = tools["scrcpy"]
        self.adb = Adb(self.adb_path)
        self.manager = DeviceManager(self.adb, self.registry)
        for message in tools["messages"]:
            self.boot_message(message)
        self.boot_message("Scanning USB devices and saved wireless endpoints...")
        self.manager.refresh(auto_connect=True)
        self.boot_message(f"Found {len(self.manager.usable_devices())} usable device(s). Active: {self.manager.active_name()}")
        self.boot_message("Deck online. Launching command interface...")
        time.sleep(0.5)
        self.main_menu()

    def main_menu(self) -> None:
        while True:
            items = [
                {"label": "Device Deck", "hint": f"{len(self.manager.usable_devices())} online / switch / rename", "action": self.device_deck},
                {"label": "Shell Bay", "hint": "one-click shell + interactive", "action": self.shell_bay},
                {"label": "Screen Mirror", "hint": "scrcpy stream + record", "action": self.mirror_menu},
                {"label": "Wireless Lab", "hint": "pair / tcpip / LAN scan", "action": self.wireless_lab},
                {"label": "ADB Command Lab", "hint": "raw adb commands", "action": self.adb_lab},
                {"label": "App Manager", "hint": "install / uninstall / launch", "action": self.app_manager},
                {"label": "File Tools", "hint": "push / pull / screenshot", "action": self.file_tools},
                {"label": "Device Intel", "hint": "props / battery / display", "action": self.device_intel},
                {"label": "Refresh Devices", "hint": "auto detect + reconnect", "action": self.manual_refresh},
                {"label": "Settings & Tools", "hint": "install / update / config", "action": self.settings},
                {"label": "Quit", "hint": "exit deck", "action": "quit"},
            ]
            choice = self.ui.menu(
                "ADBLY COMMAND DECK",
                items,
                subtitle=f"Contained tools: {core.TOOLS}  •  Config: {core.CONFIG}",
                status=self.status(),
                footer=["Ctrl+C or Q/Esc to exit from main menu.", "Tip: rename devices once, then reconnect by name from Wireless Lab."],
            )
            if choice == "quit" or choice is ui.CANCEL:
                break
        self.ui.restore()
        print(ui.RUST + "ADBLY deck closed. Tools stay installed in " + str(core.TOOLS) + ui.RESET)

    def require_device(self) -> DeviceState | None:
        device = self.manager.active()
        if not device or not device.usable:
            self.ui.message("No Active Device", ["No USB or wireless device is connected and authorized.", "Run Refresh Devices, then pick a device in Device Deck."], status=self.status())
            return None
        return device

    def show_result(self, title: str, result: dict) -> None:
        self.ui.viewer(title, format_result(result), status=self.status())

    def manual_refresh(self) -> None:
        self.boot_lines = []
        self.boot_message("Refreshing devices...")
        self.manager.refresh(auto_connect=True)
        self.boot_message(f"Found {len(self.manager.usable_devices())} usable device(s). Active: {self.manager.active_name()}")
        time.sleep(0.35)

    def choose_device(self, include_saved: bool = False) -> str | None:
        devices = self.manager.usable_devices()
        items = [
            {
                "label": f"{self.manager.registry.find_by_serial(device.serial)[0] if self.manager.registry.find_by_serial(device.serial) else device.serial}",
                "hint": f"{device.serial} • {device.model or device.product or device.state}",
                "action": lambda serial=device.serial: serial,
            }
            for device in devices
        ]
        if include_saved:
            for name, entry in self.registry.wireless_entries():
                endpoint = str((entry.get("wireless") or {}).get("endpoint") or "")
                if not endpoint:
                    continue
                items.append(
                    {
                        "label": f"CONNECT {name}",
                        "hint": endpoint,
                        "action": lambda serial=endpoint: self.connect_endpoint_and_get_serial(serial),
                    }
                )
        if not items:
            self.ui.message("No Devices", ["No usable devices found."], status=self.status())
            return None
        chosen = self.ui.menu("Pick Device", items, subtitle="Active device controls every shell, mirror, and file action.", status=self.status())
        if callable(chosen):
            chosen = chosen()
        if isinstance(chosen, str):
            return chosen
        return None

    def connect_endpoint_and_get_serial(self, endpoint: str) -> str | None:
        result = self.manager.connect_endpoint(endpoint)
        if self.manager._connected(result["out"]):
            return endpoint
        self.show_result("Connect Failed", result)
        return None

    def device_deck(self) -> None:
        while True:
            devices = self.manager.usable_devices()
            items = []
            for device in devices:
                found = self.registry.find_by_serial(device.serial)
                name = found[0] if found else device.serial
                items.append(
                    {
                        "label": f"{'★' if device.serial == self.manager.active_serial else ' '} {name}",
                        "hint": f"{device.serial} • {device.model or device.state}",
                        "action": lambda serial=device.serial: self.activate(serial),
                    }
                )
            items.extend(
                [
                    {"label": "Connect by saved device name", "hint": "fast reconnect", "action": self.connect_by_name},
                    {"label": "Rename a known device", "hint": "USB or saved wireless", "action": self.rename_device},
                    {"label": "Forget a known device", "hint": "remove from registry", "action": self.forget_device},
                    {"label": "Quick shell on active device", "hint": "one command", "action": self.quick_shell},
                    {"label": "Show known devices", "hint": "saved names + metadata", "action": self.show_known_devices},
                    {"label": "Refresh devices", "hint": "detect + auto connect", "action": self.manual_refresh},
                    {"label": "Back", "hint": "main menu", "action": "back"},
                ]
            )
            choice = self.ui.menu(
                "DEVICE DECK",
                items,
                subtitle="Plug in USB with debugging enabled, or use Wireless Lab to pair over Wi-Fi.",
                status=self.status("DEVICES"),
            )
            if choice == "back" or choice is ui.CANCEL:
                return

    def activate(self, serial: str) -> None:
        self.manager.set_active(serial)
        found = self.registry.find_by_serial(serial)
        name = found[0] if found else serial
        self.ui.message("Device Activated", [f"Active device: {name}", f"Serial: {serial}"], status=self.status(), wait=False)
        time.sleep(0.3)

    def connect_by_name(self) -> None:
        entries = self.registry.wireless_entries()
        if not entries:
            self.ui.message("No Saved Wireless Devices", ["Use Wireless Lab to save an endpoint first."], status=self.status())
            return
        items = [
            {
                "label": name,
                "hint": str((entry.get("wireless") or {}).get("endpoint") or ""),
                "action": lambda endpoint=str((entry.get("wireless") or {}).get("endpoint") or ""), label=name: self.reconnect_named(endpoint, label),
            }
            for name, entry in entries
        ]
        self.ui.menu("Reconnect By Name", items, subtitle="Saved names map directly to wireless endpoints.", status=self.status())

    def reconnect_named(self, endpoint: str, label: str) -> None:
        result = self.manager.connect_endpoint(endpoint)
        if self.manager._connected(result["out"]):
            self.ui.message("Reconnected", [f"{label} → {endpoint}"], status=self.status(), wait=False)
            time.sleep(0.35)
        else:
            self.show_result("Reconnect Failed", result)

    def rename_device(self) -> None:
        items = [
            {"label": name, "hint": str(entry.get("serial") or ""), "action": lambda name=name: name}
            for name, entry in self.registry.entries()
        ]
        if not items:
            self.ui.message("No Known Devices", ["Connect a device first."], status=self.status())
            return
        old = self.ui.menu("Rename Device", items, subtitle="Pick the device, then type its new nick name.", status=self.status())
        if not isinstance(old, str):
            return
        new = self.ui.prompt("New Device Name", "Name", default=old, status=self.status())
        if not new:
            return
        try:
            self.registry.rename(old, new)
            self.ui.message("Renamed", [f"{old} → {new}"], status=self.status(), wait=False)
            time.sleep(0.35)
        except ValueError as exc:
            self.ui.message("Rename Failed", [str(exc)], status=self.status())

    def forget_device(self) -> None:
        items = [
            {"label": name, "hint": str(entry.get("serial") or ""), "action": lambda name=name: name}
            for name, entry in self.registry.entries()
        ]
        if not items:
            self.ui.message("No Known Devices", ["Nothing to forget."], status=self.status())
            return
        name = self.ui.menu("Forget Device", items, subtitle="This only removes the saved record, not data on the phone.", status=self.status())
        if not isinstance(name, str):
            return
        if self.ui.confirm("Confirm Forget", f"Forget saved device '{name}'?", status=self.status()):
            self.registry.forget(name)
            if self.manager.active_name() == name:
                self.manager.active_serial = None
            self.ui.message("Forgotten", [f"{name} removed from registry."], status=self.status(), wait=False)
            time.sleep(0.3)

    def show_known_devices(self) -> None:
        if not self.registry.entries():
            self.ui.message("No Known Devices", [], status=self.status())
            return
        lines = ["NAME                 SERIAL                        TYPE      STATE     MODEL", "─" * 100]
        for name, entry in self.registry.entries():
            wireless = (entry.get("wireless") or {}).get("endpoint") or "-"
            lines.append(
                f"{name:<20.20} {str(entry.get('serial') or '-'):<28.28} {str(entry.get('connection') or '-'):<9.9} "
                f"{str(entry.get('state') or '-'):<9.9} {entry.get('model') or '-'}"
            )
            if wireless != "-":
                lines.append(f"{'':<20} endpoint: {wireless}")
        self.ui.viewer("Known Devices", "\n".join(lines), status=self.status())

    def shell_bay(self) -> None:
        device = self.require_device()
        if not device:
            return
        commands = [
            ("Interactive shell", "__interactive__"),
            ("One-shot shell command", "__prompt__"),
            ("Logcat live", "__logcat__"),
            ("Root access + id", "__root__"),
            ("Remount /system", "__remount__"),
            ("Battery status", "dumpsys battery"),
            ("Display metrics", "wm size; wm density"),
            ("Network interfaces", "ip addr"),
            ("Running processes", "ps -A"),
            ("Installed packages", "pm list packages -3"),
            ("Reboot device", "__reboot__"),
        ]
        while True:
            items = [
                {"label": label, "hint": f"adb -s {device.serial} shell {command}", "action": lambda command=command: self.run_shell_choice(command, device)}
                for label, command in commands
            ]
            items.append({"label": "Back", "hint": "", "action": "back"})
            choice = self.ui.menu("SHELL BAY", items, subtitle=f"Active: {self.manager.active_name()} • {device.serial}", status=self.status("SHELL"))
            if choice == "back" or choice is ui.CANCEL:
                return

    def run_shell_choice(self, command: str, device: DeviceState) -> None:
        if command == "__interactive__":
            self.adb.live(["shell"], device.serial)
            return
        if command == "__logcat__":
            self.adb.live(["logcat"], device.serial)
            return
        if command == "__root__":
            result = self.adb.run(["root"], serial=device.serial, timeout=20)
            result2 = self.adb.run(["shell", "id"], serial=device.serial, timeout=15)
            self.show_result("Root Access", {"cmd": result["cmd"] + result2["cmd"], "out": result["out"] + result2["out"], "err": result["err"] + result2["err"], "code": result2["code"], "ok": result2["ok"]})
            return
        if command == "__remount__":
            self.show_result("Remount", self.adb.run(["remount"], serial=device.serial, timeout=25))
            return
        if command == "__reboot__":
            if self.ui.confirm("Reboot", "Reboot the active device now?", status=self.status()):
                self.show_result("Reboot", self.adb.run(["reboot"], serial=device.serial, timeout=15))
            return
        if command == "__prompt__":
            self.quick_shell()
            return
        parts = shlex.split(command)
        self.show_result("Shell Output", self.adb.run(["shell", *parts], serial=device.serial, timeout=40))

    def quick_shell(self) -> None:
        device = self.require_device()
        if not device:
            return
        command = self.ui.prompt("One-Click Shell", "adb shell", default="getprop ro.product.model", status=self.status())
        if command is None or not command.strip():
            return
        try:
            parts = shlex.split(command)
        except ValueError as exc:
            self.ui.message("Shell Error", [str(exc)], status=self.status())
            return
        self.show_result("Shell Output", self.adb.run(["shell", *parts], serial=device.serial, timeout=60))

    def ensure_scrcpy(self) -> bool:
        if self.scrcpy_path and Path(self.scrcpy_path).exists():
            return True
        if not self.ui.confirm("scrcpy Missing", "Download scrcpy into the contained tools folder now?", status=self.status()):
            return False
        try:
            self.scrcpy_path = core.install_scrcpy(force=True, progress=self.boot_progress)
            return True
        except Exception as exc:
            self.ui.message("Install Failed", [str(exc)], status=self.status())
            return False

    def mirror_menu(self) -> None:
        if not self.ensure_scrcpy():
            return
        while True:
            items = [
                {"label": "Start mirror", "hint": "default scrcpy settings", "action": lambda: self.start_mirror({})},
                {"label": "Start mirror with options", "hint": "size / bitrate / audio / record", "action": self.mirror_options},
                {"label": "List running mirrors", "hint": f"{len(self.mirrors)} tracked", "action": self.list_mirrors},
                {"label": "Stop all mirrors", "hint": "terminate scrcpy processes", "action": self.stop_mirrors},
                {"label": "scrcpy help", "hint": "view supported flags", "action": self.scrcpy_help},
                {"label": "Back", "hint": "", "action": "back"},
            ]
            choice = self.ui.menu("SCREEN MIRROR", items, subtitle=f"Binary: {self.scrcpy_path}", status=self.status("MIRROR"))
            if choice == "back" or choice is ui.CANCEL:
                return

    def start_mirror(self, options: dict[str, object]) -> None:
        device = self.require_device()
        if not device or not self.ensure_scrcpy():
            return
        found = self.registry.find_by_serial(device.serial)
        name = found[0] if found else device.serial
        args = [str(self.scrcpy_path), "-s", device.serial, f"--window-title={name}"]
        if options.get("max_size"):
            args.append(f"--max-size={options['max_size']}")
        if options.get("bitrate"):
            args.append(f"--bit-rate={options['bitrate']}")
        if options.get("no_audio"):
            args.append("--no-audio")
        if options.get("fullscreen"):
            args.append("--fullscreen")
        if options.get("always_on_top"):
            args.append("--always-on-top")
        if options.get("turn_screen_off"):
            args.append("--turn-screen-off")
        if options.get("show_touches"):
            args.append("--show-touches")
        if options.get("record"):
            args.append(f"--record={options['record']}")
        creation = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                args,
                cwd=str(Path(str(self.scrcpy_path)).parent),
                creationflags=creation,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            key = str(len(self.mirrors) + 1)
            self.mirrors[key] = {"proc": proc, "device": name, "serial": device.serial, "args": args}
            self.ui.message("Mirror Launched", [f"Device: {name}", f"PID: {proc.pid}", "Close the scrcpy window to stop the stream."], status=self.status(), wait=False)
            time.sleep(0.5)
        except Exception as exc:
            self.ui.message("Mirror Failed", [str(exc), " ".join(args)], status=self.status())

    def mirror_options(self) -> None:
        device = self.require_device()
        if not device:
            return
        found = self.registry.find_by_serial(device.serial)
        name = found[0] if found else device.serial
        max_size = self.ui.prompt("Mirror Options", "Max size (0 = native)", default="1280", status=self.status()) or "0"
        bitrate = self.ui.prompt("Mirror Options", "Bitrate", default="8M", status=self.status()) or "8M"
        no_audio = self.ui.confirm("Mirror Options", "Disable audio?", status=self.status())
        fullscreen = self.ui.confirm("Mirror Options", "Launch fullscreen?", status=self.status())
        always_on_top = self.ui.confirm("Mirror Options", "Always on top?", status=self.status())
        turn_screen_off = self.ui.confirm("Mirror Options", "Turn device screen off?", status=self.status())
        show_touches = self.ui.confirm("Mirror Options", "Show touches?", status=self.status())
        record = ""
        if self.ui.confirm("Mirror Options", "Record to MP4?", status=self.status()):
            captures = core.ROOT / "captures"
            captures.mkdir(exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            record = str(self.ui.prompt("Mirror Options", "Record path", default=str(captures / f"{name}_{stamp}.mp4"), status=self.status()) or "")
        self.start_mirror(
            {
                "max_size": max_size,
                "bitrate": bitrate,
                "no_audio": no_audio,
                "fullscreen": fullscreen,
                "always_on_top": always_on_top,
                "turn_screen_off": turn_screen_off,
                "show_touches": show_touches,
                "record": record,
            }
        )

    def list_mirrors(self) -> None:
        if not self.mirrors:
            self.ui.message("Mirrors", ["No mirrors launched in this session."], status=self.status())
            return
        lines = []
        for key, info in self.mirrors.items():
            proc = info.get("proc")
            state = "running" if proc and proc.poll() is None else "stopped"
            lines.append(f"[{key}] {info.get('device')}  {info.get('serial')}  pid={getattr(proc, 'pid', '?')}  {state}")
        self.ui.message("Running Mirrors", lines, status=self.status())

    def stop_mirrors(self) -> None:
        stopped = 0
        for info in self.mirrors.values():
            proc = info.get("proc")
            if proc and proc.poll() is None:
                try:
                    proc.terminate()
                    stopped += 1
                except Exception:
                    pass
        self.mirrors.clear()
        self.ui.message("Mirrors Stopped", [f"Terminated {stopped} scrcpy process(es)."], status=self.status(), wait=False)
        time.sleep(0.35)

    def scrcpy_help(self) -> None:
        if not self.ensure_scrcpy():
            return
        result = core.run_command([str(self.scrcpy_path), "--help"], timeout=20)
        self.show_result("scrcpy Help", result)

    def wireless_lab(self) -> None:
        while True:
            items = [
                {"label": "Enable TCP/IP on USB device", "hint": "adb tcpip 5555", "action": self.enable_tcpip},
                {"label": "Connect to IP:port", "hint": "manual endpoint", "action": self.connect_manual},
                {"label": "Pair new device (Android 11+)", "hint": "pairing code + connect port", "action": self.pair_device},
                {"label": "Scan LAN for ADB port", "hint": "same Wi-Fi discovery", "action": self.scan_lan},
                {"label": "Reconnect saved device by name", "hint": "fast wireless reconnect", "action": self.connect_by_name},
                {"label": "Show mDNS services", "hint": "adb mdns services", "action": self.mdns_services},
                {"label": "Forget wireless endpoint", "hint": "clear saved address", "action": self.forget_wireless},
                {"label": "Back", "hint": "", "action": "back"},
            ]
            choice = self.ui.menu("WIRELESS LAB", items, subtitle="Android 11+ uses Wireless debugging → Pair device with code.", status=self.status("WIRELESS"))
            if choice == "back" or choice is ui.CANCEL:
                return

    def enable_tcpip(self) -> None:
        device = self.require_device()
        if not device:
            return
        if device.is_wireless:
            self.ui.message("Already Wireless", ["This device is connected over TCP/IP."], status=self.status())
            return
        port_text = self.ui.prompt("TCP/IP Mode", "Port", default="5555", status=self.status()) or "5555"
        if not port_text.isdigit():
            self.ui.message("Bad Port", ["Port must be numeric."], status=self.status())
            return
        port = int(port_text)
        result = self.manager.tcpip(device.serial, port)
        self.show_result("adb tcpip", result)
        if not result["ok"]:
            return
        ip = core.device_ip(self.adb, device.serial)
        if not ip:
            self.ui.message("IP Not Detected", ["Enable Wi-Fi on the phone, or use Connect to IP:port manually."], status=self.status())
            return
        endpoint = f"{ip}:{port}"
        if self.ui.confirm("Connect Wirelessly", f"Connect to {endpoint}?", status=self.status()):
            connected = self.manager.connect_endpoint(endpoint)
            self.show_result("adb connect", connected)
            if self.manager._connected(connected["out"]):
                found = self.registry.find_by_serial(endpoint)
                if found:
                    self.registry.set_wireless(endpoint, endpoint, found[0])

    def connect_manual(self) -> None:
        endpoint = self.ui.prompt("Wireless Connect", "IP:port", default="192.168.1.50:5555", status=self.status())
        if not endpoint:
            return
        try:
            endpoint = core.normalize_endpoint(endpoint)
        except ValueError as exc:
            self.ui.message("Bad Endpoint", [str(exc)], status=self.status())
            return
        result = self.manager.connect_endpoint(endpoint)
        self.show_result("Wireless Connect", result)
        if self.manager._connected(result["out"]):
            found = self.registry.find_by_serial(endpoint)
            if found:
                self.registry.set_wireless(endpoint, endpoint, found[0])

    def pair_device(self) -> None:
        pairing = self.ui.prompt("Pair Device", "Pairing IP:port", default="192.168.1.50:37137", status=self.status())
        if not pairing:
            return
        try:
            pairing = core.normalize_endpoint(pairing)
        except ValueError as exc:
            self.ui.message("Bad Endpoint", [str(exc)], status=self.status())
            return
        code = self.ui.prompt("Pair Device", "6-digit pairing code", password=True, status=self.status())
        if not code:
            return
        result = self.manager.pair(pairing, code)
        self.show_result("adb pair", result)
        if not result["ok"] and "successfully paired" not in result["out"].lower():
            return
        host = pairing.rsplit(":", 1)[0]
        connect = self.ui.prompt("Pair Device", "Connection IP:port", default=f"{host}:5555", status=self.status())
        if not connect:
            return
        try:
            connect = core.normalize_endpoint(connect)
        except ValueError as exc:
            self.ui.message("Bad Endpoint", [str(exc)], status=self.status())
            return
        connected = self.manager.connect_endpoint(connect)
        self.show_result("adb connect", connected)
        if self.manager._connected(connected["out"]):
            found = self.registry.find_by_serial(connect)
            if found:
                self.registry.set_wireless(connect, connect, found[0])

    def scan_lan(self) -> None:
        ip = core.local_ip()
        default = "192.168.1.0/24" if ip == "127.0.0.1" else ".".join(ip.split(".")[:3]) + ".0/24"
        cidr = self.ui.prompt("LAN Scan", "Network CIDR", default=default, status=self.status())
        if not cidr:
            return
        port_text = self.ui.prompt("LAN Scan", "ADB port", default="5555", status=self.status()) or "5555"
        if not port_text.isdigit():
            self.ui.message("Bad Port", [], status=self.status())
            return
        port = int(port_text)
        self.boot_lines = []
        self.boot_message(f"Scanning {cidr} on port {port}...")
        try:
            hosts = core.scan_network(cidr, port, progress=lambda done, total: self.boot_progress("scan", done, total) if done % 8 == 0 or done == total else None)
        except ValueError as exc:
            self.ui.message("Scan Failed", [str(exc)], status=self.status())
            return
        self.boot_message(f"Open ADB ports: {len(hosts)}")
        if not hosts:
            self.ui.message("LAN Scan", ["No devices with an open ADB port were found.", "Enable Wireless debugging or run adb tcpip over USB first."], status=self.status())
            return
        lines = []
        for host in hosts:
            endpoint = f"{host}:{port}"
            result = self.manager.connect_endpoint(endpoint)
            success = self.manager._connected(result["out"])
            lines.append(f"{endpoint:<24} {'CONNECTED' if success else 'OPEN (auth required)'}")
        self.ui.message("LAN Scan Results", lines, status=self.status())

    def mdns_services(self) -> None:
        result = self.adb.run(["mdns", "services"], timeout=25)
        self.show_result("mDNS Services", result)

    def forget_wireless(self) -> None:
        entries = self.registry.wireless_entries()
        if not entries:
            self.ui.message("No Wireless Saves", ["Nothing to forget."], status=self.status())
            return
        items = [
            {
                "label": name,
                "hint": str((entry.get("wireless") or {}).get("endpoint") or ""),
                "action": lambda name=name, entry=entry: (entry.update({"wireless": None}), self.registry.save(), name),
            }
            for name, entry in entries
        ]
        choice = self.ui.menu("Forget Wireless", items, subtitle="USB records stay saved.", status=self.status())
        if callable(choice):
            name = choice()
            self.ui.message("Wireless Forgotten", [f"Endpoint removed for {name}."], status=self.status(), wait=False)
            time.sleep(0.3)

    def adb_lab(self) -> None:
        while True:
            items = [
                {"label": "Run raw adb command", "hint": "full adb support", "action": self.raw_adb},
                {"label": "Run raw adb shell command", "hint": "with active serial", "action": self.raw_shell},
                {"label": "Show adb devices -l", "hint": "", "action": self.show_devices_raw},
                {"label": "Start adb server", "hint": "", "action": lambda: self.show_result("Start Server", self.adb.start_server())},
                {"label": "Kill adb server", "hint": "", "action": lambda: self.show_result("Kill Server", self.adb.kill_server())},
                {"label": "Wait for device", "hint": "blocks up to 60s", "action": self.wait_for_device},
                {"label": "Switch active to USB", "hint": "adb usb", "action": self.adb_usb},
                {"label": "Enable TCP/IP mode", "hint": "adb tcpip", "action": self.enable_tcpip},
                {"label": "Root / Remount / Reboot", "hint": "quick controls", "action": self.power_controls},
                {"label": "Show mDNS services", "hint": "", "action": self.mdns_services},
                {"label": "Back", "hint": "", "action": "back"},
            ]
            choice = self.ui.menu("ADB COMMAND LAB", items, subtitle="Commands run against the active device unless they are server-wide.", status=self.status("ADB"))
            if choice == "back" or choice is ui.CANCEL:
                return

    def raw_adb(self) -> None:
        command = self.ui.prompt("Raw ADB", "adb args", default="devices -l", status=self.status())
        if not command:
            return
        try:
            args = shlex.split(command)
        except ValueError as exc:
            self.ui.message("Parse Error", [str(exc)], status=self.status())
            return
        if not args:
            return
        if args[0] in ("shell", "logcat") and len(args) == 1:
            self.adb.live(args, self.manager.active_serial)
            return
        if args[0] in ("connect", "pair", "start-server", "kill-server", "devices", "mdns"):
            self.show_result("Raw ADB", self.adb.run(args, timeout=60))
            return
        self.show_result("Raw ADB", self.adb.run(args, serial=self.manager.active_serial, timeout=60))

    def raw_shell(self) -> None:
        device = self.require_device()
        if not device:
            return
        command = self.ui.prompt("Raw Shell", "shell command", default="getprop ro.build.version.release", status=self.status())
        if not command:
            return
        try:
            args = shlex.split(command)
        except ValueError as exc:
            self.ui.message("Parse Error", [str(exc)], status=self.status())
            return
        self.show_result("Raw Shell", self.adb.run(["shell", *args], serial=device.serial, timeout=60))

    def show_devices_raw(self) -> None:
        self.show_result("Devices", self.adb.run(["devices", "-l"], timeout=20))

    def wait_for_device(self) -> None:
        self.show_result("Wait For Device", self.adb.run(["wait-for-device"], timeout=60))

    def adb_usb(self) -> None:
        result = self.adb.run(["usb"], serial=self.manager.active_serial, timeout=20)
        self.show_result("adb usb", result)

    def power_controls(self) -> None:
        device = self.require_device()
        if not device:
            return
        items = [
            {"label": "adb root", "action": lambda: self.show_result("Root", self.adb.run(["root"], serial=device.serial, timeout=20))},
            {"label": "adb remount", "action": lambda: self.show_result("Remount", self.adb.run(["remount"], serial=device.serial, timeout=25))},
            {"label": "Reboot", "action": lambda: self.show_result("Reboot", self.adb.run(["reboot"], serial=device.serial, timeout=15))},
            {"label": "Reboot recovery", "action": lambda: self.show_result("Recovery", self.adb.run(["reboot", "recovery"], serial=device.serial, timeout=15))},
            {"label": "Reboot bootloader", "action": lambda: self.show_result("Bootloader", self.adb.run(["reboot", "bootloader"], serial=device.serial, timeout=15))},
            {"label": "Back", "action": "back"},
        ]
        choice = self.ui.menu("Power Controls", items, status=self.status())
        if choice == "back":
            return

    def app_manager(self) -> None:
        device = self.require_device()
        if not device:
            return
        while True:
            items = [
                {"label": "List third-party packages", "action": lambda: self.show_result("Packages", self.adb.run(["shell", "pm", "list", "packages", "-3"], serial=device.serial, timeout=30))},
                {"label": "List all packages", "action": lambda: self.show_result("All Packages", self.adb.run(["shell", "pm", "list", "packages"], serial=device.serial, timeout=30))},
                {"label": "Install APK", "hint": "adb install -r", "action": lambda: self.install_apk(device)},
                {"label": "Uninstall package", "action": lambda: self.package_action(device, "uninstall")},
                {"label": "Force-stop package", "action": lambda: self.package_action(device, "force-stop")},
                {"label": "Clear package data", "action": lambda: self.package_action(device, "clear")},
                {"label": "Launch package", "hint": "monkey launch", "action": lambda: self.package_action(device, "launch")},
                {"label": "Show APK path", "action": lambda: self.package_action(device, "path")},
                {"label": "Back", "action": "back"},
            ]
            choice = self.ui.menu("APP MANAGER", items, subtitle=f"Active: {self.manager.active_name()}", status=self.status("APPS"))
            if choice == "back" or choice is ui.CANCEL:
                return

    def install_apk(self, device: DeviceState) -> None:
        path = self.ui.prompt("Install APK", "Local APK path", status=self.status())
        if not path:
            return
        self.show_result("Install APK", self.adb.run(["install", "-r", path], serial=device.serial, timeout=180))

    def package_action(self, device: DeviceState, action: str) -> None:
        package = self.ui.prompt("Package", "Package name", default="com.example.app", status=self.status())
        if not package:
            return
        mapping = {
            "uninstall": ["uninstall", package],
            "force-stop": ["shell", "am", "force-stop", package],
            "clear": ["shell", "pm", "clear", package],
            "launch": ["shell", "monkey", "-p", package, "1"],
            "path": ["shell", "pm", "path", package],
        }
        self.show_result(action.title(), self.adb.run(mapping[action], serial=device.serial, timeout=90))

    def file_tools(self) -> None:
        device = self.require_device()
        if not device:
            return
        while True:
            items = [
                {"label": "List remote directory", "hint": "ls -la", "action": lambda: self.list_remote(device)},
                {"label": "Push file to device", "hint": "adb push", "action": lambda: self.push_file(device)},
                {"label": "Pull file/folder from device", "hint": "adb pull", "action": lambda: self.pull_file(device)},
                {"label": "Screenshot to PNG", "hint": "screencap", "action": lambda: self.screenshot(device)},
                {"label": "Record screen to MP4", "hint": "screenrecord", "action": lambda: self.screenrecord(device)},
                {"label": "Open capture folder", "hint": str(core.ROOT / "captures"), "action": self.open_capture_folder},
                {"label": "Back", "action": "back"},
            ]
            choice = self.ui.menu("FILE TOOLS", items, subtitle=f"Active: {self.manager.active_name()}", status=self.status("FILES"))
            if choice == "back" or choice is ui.CANCEL:
                return

    def list_remote(self, device: DeviceState) -> None:
        path = self.ui.prompt("Remote List", "Remote path", default="/sdcard/", status=self.status())
        if not path:
            return
        self.show_result("Remote List", self.adb.run(["shell", "ls", "-la", path], serial=device.serial, timeout=25))

    def push_file(self, device: DeviceState) -> None:
        local = self.ui.prompt("Push", "Local file path", status=self.status())
        if not local:
            return
        remote = self.ui.prompt("Push", "Remote destination", default="/sdcard/Download/", status=self.status())
        if not remote:
            return
        self.show_result("Push", self.adb.run(["push", local, remote], serial=device.serial, timeout=180))

    def pull_file(self, device: DeviceState) -> None:
        remote = self.ui.prompt("Pull", "Remote file/folder", default="/sdcard/Download/", status=self.status())
        if not remote:
            return
        local_dir = core.ROOT / "pulls"
        local_dir.mkdir(exist_ok=True)
        local = self.ui.prompt("Pull", "Local destination", default=str(local_dir), status=self.status())
        if not local:
            return
        self.show_result("Pull", self.adb.run(["pull", remote, local], serial=device.serial, timeout=180))

    def screenshot(self, device: DeviceState) -> None:
        captures = core.ROOT / "captures"
        captures.mkdir(exist_ok=True)
        found = self.registry.find_by_serial(device.serial)
        name = found[0] if found else device.serial
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default = str(captures / f"{name}_{stamp}.png")
        destination = self.ui.prompt("Screenshot", "Save PNG path", default=default, status=self.status())
        if not destination:
            return
        result = core.run_binary(self.adb.command(["exec-out", "screencap", "-p"], device.serial), Path(destination))
        self.ui.message(
            "Screenshot",
            [f"Saved: {destination}" if result["ok"] else f"Failed: {result['err']}"],
            status=self.status(),
        )

    def screenrecord(self, device: DeviceState) -> None:
        seconds = self.ui.prompt("Screen Record", "Duration in seconds", default="10", status=self.status())
        if not seconds or not seconds.isdigit():
            self.ui.message("Bad Duration", ["Use a whole number of seconds."], status=self.status())
            return
        remote = "/sdcard/adbly_capture.mp4"
        result = self.adb.run(["shell", "screenrecord", "--time-limit", seconds, remote], serial=device.serial, timeout=int(seconds) + 30)
        self.show_result("Screen Record", result)
        if not result["ok"]:
            return
        captures = core.ROOT / "captures"
        captures.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        local = captures / f"screenrecord_{stamp}.mp4"
        self.show_result("Pull Recording", self.adb.run(["pull", remote, str(local)], serial=device.serial, timeout=180))

    def open_capture_folder(self) -> None:
        folder = core.ROOT / "captures"
        folder.mkdir(exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)
        else:
            self.ui.message("Capture Folder", [str(folder)], status=self.status())

    def device_intel(self) -> None:
        device = self.require_device()
        if not device:
            return
        items = [
            {"label": "Full device report", "hint": "getprop + save metadata", "action": lambda: self.full_report(device)},
            {"label": "Battery", "action": lambda: self.show_result("Battery", self.adb.run(["shell", "dumpsys", "battery"], serial=device.serial, timeout=20))},
            {"label": "Display", "action": lambda: self.show_result("Display", self.adb.run(["shell", "wm", "size"], serial=device.serial, timeout=20))},
            {"label": "CPU / memory", "hint": "dumpsys meminfo", "action": lambda: self.show_result("Memory", self.adb.run(["shell", "dumpsys", "meminfo"], serial=device.serial, timeout=30))},
            {"label": "Storage", "hint": "df -h", "action": lambda: self.show_result("Storage", self.adb.run(["shell", "df", "-h"], serial=device.serial, timeout=20))},
            {"label": "Back", "action": "back"},
        ]
        while True:
            choice = self.ui.menu("DEVICE INTEL", items, subtitle=f"Active: {self.manager.active_name()}", status=self.status("INTEL"))
            if choice == "back" or choice is ui.CANCEL:
                return

    def full_report(self, device: DeviceState) -> None:
        core.enrich_device(self.adb, self.registry, device.serial)
        props = self.adb.run(["shell", "getprop"], serial=device.serial, timeout=30)
        found = self.registry.find_by_serial(device.serial)
        entry = found[1] if found else {}
        header = [
            f"Name      : {found[0] if found else device.serial}",
            f"Serial    : {device.serial}",
            f"Model     : {entry.get('model') or device.model or '-'}",
            f"Brand     : {entry.get('brand') or '-'}",
            f"Android   : {entry.get('android') or '-'} (SDK {entry.get('sdk') or '-'})",
            f"Connection: {device.state} / {'wireless' if device.is_wireless else 'usb'}",
            "",
            "--- getprop ---",
        ]
        self.ui.viewer("Device Report", "\n".join(header) + props["out"], status=self.status())

    def settings(self) -> None:
        while True:
            auto = "ON" if self.registry.auto_connect() else "OFF"
            items = [
                {"label": "Install / update all tools", "hint": "force fresh download", "action": self.reinstall_tools},
                {"label": f"Auto-connect saved wireless: {auto}", "hint": "toggle startup reconnect", "action": self.toggle_auto_connect},
                {"label": "Show tool paths", "action": self.show_tool_paths},
                {"label": "Open device registry", "hint": str(core.CONFIG), "action": self.open_config},
                {"label": "Clear device registry", "hint": "forget all saved devices", "action": self.clear_registry},
                {"label": "About", "action": self.about},
                {"label": "Back", "action": "back"},
            ]
            choice = self.ui.menu("SETTINGS & TOOLS", items, subtitle=f"Tools folder: {core.TOOLS}", status=self.status("SETTINGS"))
            if choice == "back" or choice is ui.CANCEL:
                return

    def reinstall_tools(self) -> None:
        if not self.ui.confirm("Reinstall Tools", "Download fresh ADB and scrcpy into tools/?", status=self.status()):
            return
        self.boot_lines = []
        tools = core.bootstrap(force=True, progress=self.boot_progress)
        self.adb_path = tools["adb"]
        self.scrcpy_path = tools["scrcpy"]
        self.adb = Adb(self.adb_path)
        self.manager = DeviceManager(self.adb, self.registry)
        self.manager.refresh(auto_connect=True)
        self.ui.message("Tools Updated", tools["messages"] + [f"Active: {self.manager.active_name()}"], status=self.status())

    def toggle_auto_connect(self) -> None:
        value = self.registry.toggle_auto_connect()
        self.ui.message("Auto Connect", [f"Saved wireless auto-connect is now {'ON' if value else 'OFF'}."], status=self.status(), wait=False)
        time.sleep(0.35)

    def show_tool_paths(self) -> None:
        lines = [
            f"Root        : {core.ROOT}",
            f"Tools       : {core.TOOLS}",
            f"Cache       : {core.CACHE}",
            f"Config      : {core.CONFIG}",
            f"ADB         : {self.adb_path or 'MISSING'}",
            f"scrcpy      : {self.scrcpy_path or 'MISSING'}",
            f"Platform    : {sys.platform} / {os.name}",
        ]
        self.ui.message("Tool Paths", lines, status=self.status())

    def open_config(self) -> None:
        if os.name == "nt":
            os.startfile(core.CONFIG)
        else:
            self.ui.viewer("Device Registry", core.CONFIG.read_text(encoding="utf-8"), status=self.status())

    def clear_registry(self) -> None:
        if not self.ui.confirm("Clear Registry", "Forget every saved device name and endpoint?", status=self.status()):
            return
        core.CONFIG.unlink(missing_ok=True)
        self.registry = Registry()
        self.manager = DeviceManager(self.adb, self.registry)
        self.manager.refresh(auto_connect=False)
        self.ui.message("Registry Cleared", ["All saved names and wireless endpoints were removed."], status=self.status())

    def about(self) -> None:
        self.ui.message(
            "About ADBLY",
            [
                "ADBLY — autonomous ADB + scrcpy utility.",
                "",
                "• Contained tool folder: tools/platform-tools + tools/scrcpy",
                "• Auto detection, naming, rename, switching, reconnect by name",
                "• USB debugging, Android 11+ pairing, TCP/IP, LAN discovery",
                "• Shell, scrcpy mirror, files, apps, device info, raw adb",
                "",
                "No admin rights. No global PATH changes. No Python packages required.",
            ],
            status=self.status(),
        )


def core_progress(done: int, total: int) -> str:
    return ui.progress_bar(done, total, 30)


def doctor() -> None:
    adb, scrcpy = core.resolve_tools()
    registry = Registry()
    manager = DeviceManager(Adb(adb), registry)
    manager.refresh(auto_connect=False)
    print("ADBLY doctor")
    print(f"root      : {core.ROOT}")
    print(f"tools     : {core.TOOLS}")
    print(f"config    : {core.CONFIG}")
    print(f"adb       : {adb or 'MISSING'}")
    print(f"scrcpy    : {scrcpy or 'MISSING'}")
    print(f"devices   : {len(manager.usable_devices())}")
    for device in manager.usable_devices():
        found = registry.find_by_serial(device.serial)
        print(f"  - {found[0] if found else device.serial} | {device.serial} | {device.model}")


def main() -> int:
    parser = argparse.ArgumentParser(description="ADBLY Command Deck")
    parser.add_argument("--install", action="store_true", help="force reinstall ADB and scrcpy into tools/")
    parser.add_argument("--doctor", action="store_true", help="print tool and device status, then exit")
    args = parser.parse_args()
    app = None
    try:
        if args.doctor:
            doctor()
            return 0
        app = App(force_install=args.install)
        app.run()
        return 0
    except KeyboardInterrupt:
        ui.restore_screen()
        print("\nInterrupted.")
        return 130
    except Exception:
        ui.restore_screen()
        traceback.print_exc()
        return 1
    finally:
        if app is not None:
            app.ui.restore()


if __name__ == "__main__":
    raise SystemExit(main())
