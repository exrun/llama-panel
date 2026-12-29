"""仓库页：同步状态、快进、版本切换、构建配置。"""

from __future__ import annotations

import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk, Pango  # noqa: E402

from ..services import builder, config, detect, gitrepo  # noqa: E402
from ..services.tasks import Job  # noqa: E402
from . import dialogs, widgets  # noqa: E402


def _backends() -> list[str]:
    return list(builder.load_backends().keys())


def _backend_labels() -> list[str]:
    return [builder.backend_label(name) for name in _backends()]


def _stamp() -> tuple[str, str]:
    now = time.localtime()
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", now), time.strftime("%m-%d %H:%M", now)


def _clear(box: Gtk.Box) -> None:
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


class ReposPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.cfg = win.cfg
        self.body = widgets.page_box()
        self.append(widgets.scrolled(self.body))
        self.refresh()

    # -- 页面 ---------------------------------------------------------
    def refresh(self) -> None:
        _clear(self.body)
        self.body.append(
            widgets.page_header(
                "仓库",
                f"共 {len(self.cfg.repos)} 个仓库 · 同步状态以最近一次「获取更新」为准",
                [
                    widgets.button(
                        "添加仓库",
                        icon="list-add-symbolic",
                        css="suggested-action",
                        on_click=self._add_repo,
                    )
                ],
            )
        )
        if not self.cfg.repos:
            self.body.append(self._empty_state())
            return
        for repo in self.cfg.repos:
            self.body.append(self._repo_card(repo))

    def _empty_state(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        status = Adw.StatusPage(
            icon_name="folder-symbolic",
            title="还没有仓库",
            description="添加一个已经 clone 的 llama.cpp 仓库，就能查看同步状态并一键编译。",
        )
        status.set_child(
            widgets.center(widgets.button("添加仓库", css="suggested-action", on_click=self._add_repo))
        )
        box.append(status)
        suggestion = Path.home() / "llama.cpp"
        if suggestion.is_dir():
            card = widgets.card()
            card.append(widgets.label(f"检测到 {suggestion}", "title-3"))
            card.append(widgets.dim("可以直接把它加进来，面板会自动生成 ROCm / Vulkan / CPU 构建配置。"))
            card.append(
                widgets.button(
                    "添加这个仓库",
                    css="suggested-action",
                    on_click=lambda: self._add_path(str(suggestion)),
                )
            )
            box.append(card)
        return box

    def _repo_card(self, repo: dict) -> Gtk.Box:
        card = widgets.card(spacing=12)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        titles.set_hexpand(True)
        titles.append(widgets.label(repo["name"], "title-3"))
        path_label = widgets.dim(repo["path"], selectable=True)
        path_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        path_label.set_max_width_chars(80)
        titles.append(path_label)
        header.append(titles)

        text, kind = self._sync_state(repo)
        header.append(widgets.pill(text, kind))
        header.append(
            widgets.button("获取更新", icon="view-refresh-symbolic", on_click=lambda: self._fetch(repo))
        )
        header.append(self._repo_menu(repo))
        card.append(header)

        meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        meta.append(widgets.pill(f"分支 {repo.get('branch') or '未知'}", "neutral"))
        last = repo.get("last_fetch") or {}
        if last.get("head"):
            meta.append(widgets.pill(f"HEAD {last['head']}", "neutral"))
        if last.get("remote_head"):
            meta.append(widgets.pill(f"远端 {last['remote_head']}", "neutral"))
        detail = last.get("at_display") or "尚未获取"
        meta.append(widgets.dim(f"上次获取：{detail}"))
        if repo.get("pin"):
            meta.append(widgets.pill(f"已锁定 {repo['pin'].get('value')}", "accent"))
        card.append(meta)

        dirty = last.get("dirty")
        if isinstance(dirty, int) and dirty > 0:
            card.append(
                widgets.label(
                    f"工作区有 {dirty} 个未提交修改，快进会被拒绝（不会动你的改动）",
                    "warning",
                    wrap=True,
                )
            )

        if repo.get("pin"):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.append(widgets.dim("该仓库已锁定，不会跟随远端更新。"))
            row.append(widgets.button("解除锁定", css="flat", on_click=lambda: self._unpin(repo)))
            card.append(row)

        card.append(Gtk.Separator())
        card.append(self._profiles_block(repo))
        return card

    def _profiles_block(self, repo: dict) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(widgets.label("构建配置", "heading"))
        head.append(widgets.spacer())
        head.append(
            widgets.button(
                "新建",
                icon="list-add-symbolic",
                css="flat",
                on_click=lambda: self._edit_profile(repo, None),
            )
        )
        box.append(head)

        profiles = self.cfg.profiles_of(repo["id"])
        if not profiles:
            box.append(widgets.dim("还没有构建配置。"))
            return box

        listing = widgets.listbox()
        for profile in profiles:
            listing.append(self._profile_row(repo, profile))
        box.append(listing)
        return box

    def _profile_row(self, repo: dict, profile: dict) -> Adw.ActionRow:
        backend = profile.get("backend", "cpu")
        label_map = {
            "hip": ("ROCm", "accent"),
            "vulkan": ("Vulkan", "neutral"),
            "cuda": ("CUDA", "accent"),
            "metal": ("Metal", "accent"),
            "cpu": ("CPU", "neutral"),
        }
        text, kind = label_map.get(backend, (backend, "neutral"))
        last = profile.get("last_build") or {}
        subtitle = profile.get("build_dir", "")
        if last.get("result") == "ok":
            subtitle += f" · 上次成功 {str(last.get('at', ''))[:10]}"
        row = Adw.ActionRow(title=profile["name"], subtitle=subtitle)
        row.add_prefix(widgets.pill(text, kind))
        row.add_suffix(
            widgets.button(
                "编译并安装",
                icon="system-run-symbolic",
                css="suggested-action",
                on_click=lambda: self._build(repo, profile),
            )
        )
        row.add_suffix(
            widgets.button(
                icon="document-edit-symbolic",
                css="flat",
                tooltip="编辑",
                on_click=lambda: self._edit_profile(repo, profile),
            )
        )
        row.add_suffix(
            widgets.button(
                icon="user-trash-symbolic",
                css="flat",
                tooltip="删除",
                on_click=lambda: self._delete_profile(repo, profile),
            )
        )
        return row

    def _repo_menu(self, repo: dict) -> Gtk.MenuButton:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        def item(text: str, callback, sensitive: bool = True) -> None:
            button = Gtk.Button(label=text, sensitive=sensitive)
            button.add_css_class("flat")
            button.set_halign(Gtk.Align.FILL)
            button.get_child().set_xalign(0.0)
            button.connect("clicked", lambda *_: (popover.popdown(), callback()))
            box.append(button)

        last = repo.get("last_fetch") or {}
        behind = last.get("behind")
        item(
            "快进到远端",
            lambda: self._fast_forward(repo),
            sensitive=bool(behind) and not repo.get("pin"),
        )
        item("切换到 tag / commit…", lambda: self._choose_ref(repo))
        item(
            "回滚到上次更新前",
            lambda: self._rollback(repo),
            sensitive=bool(last.get("prev_head")),
        )
        item("在文件管理器中打开", lambda: self._open_folder(repo["path"]))
        box.append(Gtk.Separator())
        item("移除仓库", lambda: self._remove_repo(repo))

        popover.set_child(box)
        button = Gtk.MenuButton(icon_name="view-more-symbolic")
        button.add_css_class("flat")
        button.set_popover(popover)
        return button

    # -- 同步 ---------------------------------------------------------
    def _sync_state(self, repo: dict) -> tuple[str, str]:
        last = repo.get("last_fetch")
        if not last:
            return "未获取", "neutral"
        ahead, behind = last.get("ahead"), last.get("behind")
        if ahead is None or behind is None:
            return "无法比较", "warn"
        if ahead and behind:
            return f"已分叉 +{ahead}/-{behind}", "err"
        if behind:
            return f"落后 {behind}", "warn"
        if ahead:
            return f"领先 {ahead}", "accent"
        return "已同步", "ok"

    def _fetch(self, repo: dict) -> None:
        job = Job("fetch", f"获取更新 · {repo['name']}")

        def work(j: Job) -> None:
            ok, output = gitrepo.fetch(repo["path"], repo["remote"], repo["branch"])
            j.add_line(output or ("获取完成" if ok else "获取失败"))
            state = gitrepo.state(repo["path"], repo["remote"], repo["branch"])
            at, display = _stamp()
            repo["last_fetch"] = {
                "at": at,
                "at_display": display,
                "result": "ok" if ok else "error",
                "head": state["head"],
                "remote_head": state.get("remote_head", ""),
                "upstream": state.get("upstream", ""),
                "ahead": state["ahead"],
                "behind": state["behind"],
                "dirty": state["dirty"],
            }
            self.cfg.save()
            GLib.idle_add(self.refresh)
            if not ok:
                raise RuntimeError(output.splitlines()[-1] if output else "git fetch 失败")

        self.win.tasks.submit(job, work)

    def _fast_forward(self, repo: dict) -> None:
        last = repo.get("last_fetch") or {}
        if repo.get("pin"):
            dialogs.alert(self.win, "仓库已锁定", "先解除锁定，或直接切换到目标版本。", "warning")
            return
        behind = last.get("behind")
        if behind is None:
            dialogs.alert(self.win, "还没有同步信息", "先点一次「获取更新」。", "warning")
            return
        if behind == 0:
            self.win.toast("已经是最新")
            return
        if last.get("dirty"):
            dialogs.alert(
                self.win,
                "工作区有未提交修改",
                "为了避免覆盖你的改动，面板不会快进。请先提交或 stash，然后重新获取。",
                "warning",
            )
            return
        upstream = last.get("upstream") or f"{repo['remote']}/{repo['branch']}"
        commits = gitrepo.log(repo["path"], f"HEAD..{upstream}", 12)
        body = "\n".join(commits[:10]) or f"将更新 {behind} 个提交。"
        prev_head = last.get("head")

        def accept() -> None:
            job = Job("merge", f"快进 · {repo['name']}")

            def work(j: Job) -> None:
                ok, output = gitrepo.fast_forward(repo["path"], repo["remote"], repo["branch"])
                j.add_line(output or ("更新完成" if ok else "更新失败"))
                state = gitrepo.state(repo["path"], repo["remote"], repo["branch"])
                at, display = _stamp()
                repo["last_fetch"] = {
                    "at": at,
                    "at_display": display,
                    "result": "ok" if ok else "error",
                    "head": state["head"],
                    "remote_head": state.get("remote_head", ""),
                    "upstream": state.get("upstream", ""),
                    "ahead": state["ahead"],
                    "behind": state["behind"],
                    "dirty": state["dirty"],
                    "prev_head": prev_head,
                }
                self.cfg.save()
                GLib.idle_add(self.refresh)
                if not ok:
                    raise RuntimeError(output.splitlines()[-1] if output else "快进失败")

            self.win.tasks.submit(job, work)

        dialogs.confirm(self.win, f"更新到 {upstream}", body, accept, accept_label="快进")

    def _rollback(self, repo: dict) -> None:
        last = repo.get("last_fetch") or {}
        commit = last.get("prev_head")
        if not commit:
            return

        def accept() -> None:
            job = Job("rollback", f"回滚 · {repo['name']}")

            def work(j: Job) -> None:
                ok, output = gitrepo.reset_hard(repo["path"], commit)
                j.add_line(output or ("回滚完成" if ok else "回滚失败"))
                state = gitrepo.state(repo["path"], repo["remote"], repo["branch"])
                at, display = _stamp()
                repo["last_fetch"] = {
                    "at": at,
                    "at_display": display,
                    "head": state["head"],
                    "remote_head": state.get("remote_head", ""),
                    "upstream": state.get("upstream", ""),
                    "ahead": state["ahead"],
                    "behind": state["behind"],
                    "dirty": state["dirty"],
                }
                self.cfg.save()
                GLib.idle_add(self.refresh)
                if not ok:
                    raise RuntimeError(output)

            self.win.tasks.submit(job, work)

        dialogs.confirm(
            self.win,
            f"回滚到 {commit[:9]}",
            "会丢弃工作区里未提交的修改，并重置到该提交。",
            accept,
            accept_label="回滚",
            destructive=True,
        )

    def _choose_ref(self, repo: dict) -> None:
        tags = gitrepo.tags(repo["path"], 60)
        if not tags:
            dialogs.alert(self.win, "没有可用的 tag", "也可以直接填 branch 或 commit。", "info")

        def accept(ref: str) -> None:
            job = Job("checkout", f"切换版本 · {repo['name']}")

            def work(j: Job) -> None:
                ok, output = gitrepo.checkout(repo["path"], ref)
                j.add_line(output or f"已切换到 {ref}")
                if not ok:
                    raise RuntimeError(output)
                is_tag = any(tag["name"] == ref for tag in tags)
                repo["pin"] = {"kind": "tag" if is_tag else "ref", "value": ref}
                state = gitrepo.state(repo["path"], repo["remote"], repo["branch"])
                at, display = _stamp()
                repo["last_fetch"] = {
                    "at": at,
                    "at_display": display,
                    "head": state["head"],
                    "remote_head": state.get("remote_head", ""),
                    "upstream": state.get("upstream", ""),
                    "ahead": state["ahead"],
                    "behind": state["behind"],
                    "dirty": state["dirty"],
                }
                self.cfg.save()
                GLib.idle_add(self.refresh)

            self.win.tasks.submit(job, work)

        dialogs.choose_ref(self.win, repo, tags, accept)

    def _unpin(self, repo: dict) -> None:
        job = Job("checkout", f"解除锁定 · {repo['name']}")

        def work(j: Job) -> None:
            ok, output = gitrepo.checkout(repo["path"], repo["branch"])
            j.add_line(output or "已切回分支")
            if not ok:
                raise RuntimeError(output)
            repo["pin"] = None
            self.cfg.save()
            GLib.idle_add(self.refresh)

        self.win.tasks.submit(job, work)

    # -- 仓库增删 -----------------------------------------------------
    def _add_repo(self) -> None:
        dialogs.choose_folder(self.win, "选择 llama.cpp 仓库", self._add_path)

    def _add_path(self, path: str) -> None:
        info = gitrepo.validate(path)
        if not info["ok"]:
            dialogs.alert(self.win, "无法添加", info.get("error", "未知错误"), "error")
            return
        root = info["root"]
        if any(repo["path"] == root for repo in self.cfg.repos):
            dialogs.alert(self.win, "已经添加过了", root, "info")
            return
        if info.get("warnings"):
            root = info["root"]
        repo = {
            "id": config.new_id("rp"),
            "name": Path(root).name or root,
            "path": root,
            "remote": info.get("remote") or "origin",
            "branch": info.get("branch") or "master",
            "pin": None,
            "last_fetch": None,
        }
        self.cfg.insert("repos", repo)
        profiles = builder.default_profiles(repo, self.win.info)
        for profile in profiles:
            profile["repo_id"] = repo["id"]
            self.cfg.insert("profiles", profile)
        self.cfg.save()
        self.refresh()
        self.win.toast(f"已添加，生成了 {len(profiles)} 个构建配置")
        if info.get("warnings"):
            dialogs.alert(self.win, "已添加，但有警告", "\n".join(info["warnings"]), "warning")
        self.win.pages["installs"].refresh()

    def _remove_repo(self, repo: dict) -> None:
        def accept() -> None:
            for profile in list(self.cfg.profiles_of(repo["id"])):
                self.cfg.remove("profiles", profile["id"])
            self.cfg.remove("repos", repo["id"])
            self.cfg.save()
            self.refresh()
            self.win.toast("仓库已移除（已安装的版本会保留）")

        dialogs.confirm(
            self.win,
            f"移除仓库「{repo['name']}」",
            "只从面板移除，不会删除磁盘上的文件；对应的构建配置会一起移除。",
            accept,
            accept_label="移除",
            destructive=True,
        )

    def _open_folder(self, path: str) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(Path(path).as_uri(), None)
        except Exception as exc:  # noqa: BLE001
            dialogs.alert(self.win, "打不开", str(exc), "error")

    # -- 构建配置 -----------------------------------------------------
    def _edit_profile(self, repo: dict, profile: dict | None) -> None:
        _ProfileDialog(self.win, repo, profile, on_saved=self.refresh).present()

    def _delete_profile(self, repo: dict, profile: dict) -> None:
        def accept() -> None:
            self.cfg.remove("profiles", profile["id"])
            self.cfg.save()
            self.refresh()

        dialogs.confirm(
            self.win,
            f"删除构建配置「{profile['name']}」",
            "不会删除构建目录和已安装的版本。",
            accept,
            accept_label="删除",
            destructive=True,
        )

    def _build(self, repo: dict, profile: dict) -> None:
        job = Job("build", f"编译 · {profile['name']}")

        def work(j: Job) -> None:
            builder.build(j, self.cfg, profile, repo, self.win.info)
            GLib.idle_add(self._after_build, j)

        self.win.tasks.submit(job, work)
        self.win.toast("已加入构建队列")

    def _after_build(self, job: Job) -> None:
        self.refresh()
        self.win.pages["installs"].refresh()
        self.win.pages["presets"].refresh_installs()
        if job.result.get("install_id"):
            install = self.cfg.get("installs", job.result["install_id"])
            name = install["name"] if install else "新版本"
            self.win.toast(f"编译完成：{name}")


class _ProfileDialog(Gtk.Dialog):
    def __init__(self, win, repo: dict, profile: dict | None, on_saved):
        editing = profile is not None
        super().__init__(
            transient_for=win,
            modal=True,
            title="编辑构建配置" if editing else "新建构建配置",
        )
        self.win = win
        self.repo = repo
        self.editing = editing
        self.on_saved = on_saved
        self.add_button("取消", Gtk.ResponseType.CANCEL)
        self.add_button("保存", Gtk.ResponseType.OK)
        self.set_default_size(620, 600)
        self.connect("response", self._on_response)
        dialogs.hold(self)
        self.connect("destroy", lambda widget: dialogs.release(widget))

        info = win.info
        base = profile or builder.make_profile(
            repo,
            "hip" if info["rocm"]["installed"] and detect.amd_arch(info) else "cpu",
            detect.amd_arch(info) if info["rocm"]["installed"] else "",
            info,
        )
        self.base = base

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(16)
        outer.set_margin_bottom(16)
        outer.set_margin_start(16)
        outer.set_margin_end(16)

        listing = widgets.listbox()

        name_row, self.name_entry = widgets.entry_row("名称", "在面板里显示的名字", base.get("name", ""))
        listing.append(name_row)

        self.backend_combo, _ = widgets.combo_row(
            "后端",
            "只列出当前系统支持的后端；选错会在编译前被预检拦下",
            _backend_labels(),
            self._backend_index(base),
            self._backend_changed,
        )
        listing.append(self.backend_combo)

        arch_row, self.arch_entry = widgets.entry_row(
            "gfx 架构", "HIP 构建必填，例如 gfx906", base.get("arch", ""), placeholder="gfx906"
        )
        listing.append(arch_row)

        dir_row, self.dir_entry = widgets.entry_row(
            "构建目录", "留空则使用仓库下的 build-panel-*", base.get("build_dir", "")
        )
        listing.append(dir_row)

        jobs_row, self.jobs_spin = widgets.spin_row(
            "构建并发", "内存不足时降到 4~8", base.get("jobs", 16), 1, 128, 1, 0
        )
        listing.append(jobs_row)

        self.native_row, self.native_switch = widgets.switch_row(
            "为本机 CPU 优化", "GGML_NATIVE=ON，产物不可移植到其它 CPU", bool(base.get("native", True))
        )
        listing.append(self.native_row)
        outer.append(listing)

        outer.append(widgets.label("额外 CMake 变量（每行 KEY=VALUE）", "dim-label"))
        self.vars_view = Gtk.TextView()
        self.vars_view.add_css_class("mono")
        self.vars_view.get_buffer().set_text(self._render_vars(base.get("cmake_vars") or {}))
        scroller = Gtk.ScrolledWindow()
        scroller.set_child(self.vars_view)
        scroller.set_min_content_height(110)
        scroller.add_css_class("preview")
        outer.append(scroller)

        if info["rocm"]["installed"]:
            outer.append(
                widgets.dim(f"ROCm {info['rocm']['version']} · clang {info['rocm']['clang'] or '未找到'}")
            )
        self.get_content_area().append(outer)
        self._backend_changed(self.backend_combo.get_selected())

    def _backend_index(self, profile: dict) -> int:
        backend = profile.get("backend", "cpu")
        backends = _backends()
        if backend in backends:
            return backends.index(backend)
        return backends.index("cpu") if "cpu" in backends else 0

    def _backend_changed(self, index: int) -> None:
        backends = _backends()
        backend = backends[index] if 0 <= index < len(backends) else "cpu"
        self.arch_entry.set_sensitive(backend == "hip")

    def _render_vars(self, variables: dict) -> str:
        return "\n".join(f"{key}={value}" for key, value in variables.items())

    def _parse_vars(self) -> dict:
        buffer = self.vars_view.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        variables = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if key:
                variables[key] = value
        return variables

    def _on_response(self, _dialog, response) -> None:
        if response != Gtk.ResponseType.OK:
            self.destroy()
            return
        name = self.name_entry.get_text().strip()
        if not name:
            dialogs.alert(self.win, "名称不能为空", "给这个构建配置起个名字。", "warning")
            return
        backends = _backends()
        index = self.backend_combo.get_selected()
        backend = backends[index] if 0 <= index < len(backends) else "cpu"
        arch = self.arch_entry.get_text().strip()
        build_dir = self.dir_entry.get_text().strip()
        if not build_dir:
            build_dir = str(Path(self.repo["path"]) / f"build-panel-{backend}-{arch or 'cpu'}")
        data = dict(self.base)
        data.update(
            {
                "name": name,
                "backend": backend,
                "arch": arch if backend == "hip" else "",
                "build_dir": build_dir,
                "jobs": int(self.jobs_spin.get_value()),
                "native": bool(self.native_switch.get_active()),
                "cmake_vars": self._parse_vars(),
                "repo_id": self.repo["id"],
            }
        )
        if self.editing:
            self.base.update(data)
        else:
            data["id"] = config.new_id("pf")
            self.win.cfg.insert("profiles", data)
        self.win.cfg.save()
        self.destroy()
        self.on_saved()
