"""版本页：已登记的可运行二进制。"""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from ..services import installs  # noqa: E402
from ..services.tasks import Job  # noqa: E402
from . import dialogs, widgets  # noqa: E402

BACKEND_LABELS = {
    "hip": ("ROCm", "accent"),
    "vulkan": ("Vulkan", "neutral"),
    "cuda": ("CUDA", "accent"),
    "metal": ("Metal", "accent"),
    "cpu": ("CPU", "neutral"),
}


def _clear(box: Gtk.Box) -> None:
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


class InstallsPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.cfg = win.cfg
        self.body = widgets.page_box()
        self.append(widgets.scrolled(self.body))
        self.refresh()

    def refresh(self) -> None:
        _clear(self.body)
        self.body.append(
            widgets.page_header(
                "版本",
                f"共 {len(self.cfg.installs)} 个可运行版本 · 每个版本是一套独立的 bin + 动态库",
                [
                    widgets.button(
                        "导入目录",
                        icon="document-open-symbolic",
                        on_click=self._import,
                    )
                ],
            )
        )
        if not self.cfg.installs:
            status = Adw.StatusPage(
                icon_name="package-x-generic-symbolic",
                title="还没有版本",
                description="去「仓库」页编译一个，或者导入现成的 llama.cpp 二进制目录。",
            )
            status.set_child(
                widgets.center(widgets.button("导入目录", css="suggested-action", on_click=self._import))
            )
            self.body.append(status)
            return

        default_id = self.cfg.settings.get("default_install")
        for install in self.cfg.installs:
            self.body.append(self._card(install, install.get("id") == default_id))

    def _card(self, install: dict, is_default: bool) -> Gtk.Box:
        card = widgets.card(spacing=10)
        valid = installs.valid(install)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        titles.set_hexpand(True)
        titles.append(widgets.label(install.get("name", "未命名"), "title-3"))
        if install.get("version_line"):
            titles.append(widgets.dim(install["version_line"]))
        header.append(titles)
        if is_default:
            header.append(widgets.pill("默认", "accent"))
        text, kind = BACKEND_LABELS.get(
            install.get("backend", "cpu"), (install.get("backend", ""), "neutral")
        )
        header.append(widgets.pill(text, kind))
        if install.get("kind") == "imported":
            header.append(widgets.pill("导入", "neutral"))
        if not valid:
            header.append(widgets.pill("文件缺失", "err"))
        if not is_default:
            header.append(
                widgets.button(
                    "设为默认",
                    css="flat",
                    on_click=lambda: self._set_default(install),
                )
            )
        header.append(
            widgets.button(
                icon="folder-open-symbolic",
                css="flat",
                tooltip="在文件管理器中打开",
                on_click=lambda: self._open_folder(install.get("path", "")),
            )
        )
        header.append(
            widgets.button(
                icon="user-trash-symbolic",
                css="flat",
                tooltip="删除",
                on_click=lambda: self._remove(install),
            )
        )
        card.append(header)

        path_label = widgets.dim(install.get("path", ""), selectable=True)
        card.append(path_label)

        for device in install.get("devices") or []:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.append(widgets.pill(device.get("id", ""), "ok"))
            row.append(widgets.dim(device.get("name", "")))
            card.append(row)

        toolchain = install.get("toolchain") or {}
        parts = []
        for key, value in toolchain.items():
            if not value:
                continue
            text = str(value)
            if text.lower().startswith(key.lower()):
                text = text[len(key) :].lstrip(" :")
            parts.append(f"{key} {text}")
        if parts:
            card.append(widgets.dim(" · ".join(parts)))
        return card

    def _set_default(self, install: dict) -> None:
        installs.set_default(self.cfg, install["id"])
        self.refresh()
        self.win.toast(f"默认版本：{install.get('name')}")

    def _open_folder(self, path: str) -> None:
        if not path:
            return
        try:
            Gio.AppInfo.launch_default_for_uri(Path(path).as_uri(), None)
        except Exception as exc:  # noqa: BLE001
            dialogs.alert(self.win, "打不开", str(exc), "error")

    def _remove(self, install: dict) -> None:
        def accept() -> None:
            installs.remove(self.cfg, install)
            self.refresh()
            self.win.pages["presets"].refresh_installs()
            self.win.toast("版本已移除")

        body = (
            "已安装的版本目录会被移到 .trash。"
            if install.get("managed")
            else "这是导入的目录，只会从面板移除，不会删除文件。"
        )
        dialogs.confirm(
            self.win,
            f"删除版本「{install.get('name')}」",
            body,
            accept,
            accept_label="删除",
            destructive=True,
        )

    def _import(self) -> None:
        dialogs.choose_folder(self.win, "选择包含 llama-server / llama-cli 的目录", self._do_import)

    def _do_import(self, path: str) -> None:
        job = Job("import", f"导入版本 · {Path(path).name}")

        def work(j: Job) -> None:
            j.add_line(f"探测 {path} …")
            install = installs.import_directory(self.cfg, path)
            j.add_line(f"版本：{install.get('version_line', '')}")
            for device in install.get("devices", []):
                j.add_line(f"设备：{device['id']}  {device['name']}")
            j.result["install_id"] = install["id"]
            GLib.idle_add(self._after_import, install)

        self.win.tasks.submit(job, work)

    def _after_import(self, install: dict) -> None:
        self.refresh()
        self.win.pages["presets"].refresh_installs()
        self.win.toast(f"已导入：{install.get('name')}")
