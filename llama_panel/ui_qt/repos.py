"""Repositories page: sync status, fast-forward, ref pinning, build profiles."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QMenu,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..services import builder, config, detect, gitrepo, toolchain
from ..services.tasks import Job, run_command
from . import dialogs, widgets

BACKEND_PILL = {
    "hip": ("ROCm", "accent"),
    "vulkan": ("Vulkan", "neutral"),
    "cuda": ("CUDA", "accent"),
    "metal": ("Metal", "accent"),
    "cpu": ("CPU", "neutral"),
}


def _stamp() -> tuple[str, str]:
    now = time.localtime()
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", now), time.strftime("%m-%d %H:%M", now)


class ReposPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.cfg = win.cfg
        self.setObjectName("pageRoot")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.body = QWidget()
        self.body.setObjectName("scrollInner")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(18, 18, 18, 18)
        self.body_layout.setSpacing(14)
        self.body_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self.body)
        outer.addWidget(scroll)
        self.refresh()

    # -- page -------------------------------------------------------------
    def refresh(self) -> None:
        widgets.clear_layout(self.body_layout)
        download_button = widgets.button("下载官方仓库", on_click=self._download_official)
        add_button = widgets.button("添加仓库", "primary", self._add_repo)
        self.body_layout.addWidget(
            widgets.page_header(
                "仓库",
                f"共 {len(self.cfg.repos)} 个仓库 · 同步状态以最近一次「获取更新」为准",
                [download_button, add_button],
            )
        )
        missing_base = [
            entry for entry in toolchain.status(self.win.info) if entry["required"] and not entry["ok"]
        ]
        if missing_base:
            warning = widgets.card(spacing=8)
            warning.layout().addWidget(widgets.card_title("编译环境不完整"))
            missing = [entry for entry in missing_base if entry.get("state") != toolchain.STATE_BROKEN]
            broken = [entry for entry in missing_base if entry.get("state") == toolchain.STATE_BROKEN]
            parts = []
            if missing:
                parts.append("缺少（未安装）：" + "、".join(entry["label"] for entry in missing))
            if broken:
                parts.append(
                    "不完整或不可用："
                    + "、".join(
                        f"{entry['label']}（{entry.get('missing_detail') or '可用性检测未通过'}）"
                        for entry in broken
                    )
                )
            warning.layout().addWidget(
                widgets.label(
                    "；".join(parts) + "。可以在「环境」页一键安装或清理并重装，完成后即可编译 llama.cpp。",
                    "warnText",
                    wrap=True,
                )
            )
            warning.layout().addWidget(
                widgets.button("打开环境页", "primary", lambda: self.win.show_page("environment")),
                0,
                Qt.AlignmentFlag.AlignLeft,
            )
            self.body_layout.addWidget(warning)
        if not self.cfg.repos:
            self.body_layout.addWidget(self._empty_state())
            return
        for repo in self.cfg.repos:
            self.body_layout.addWidget(self._repo_card(repo))

    def _empty_state(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        actions = widgets.hbox_layout(
            widgets.button("下载官方仓库", "primary", self._download_official),
            widgets.button("添加仓库", on_click=self._add_repo),
            spacing=8,
        )
        action_widget = QWidget()
        action_widget.setLayout(actions)
        layout.addWidget(
            widgets.empty_state(
                "还没有仓库",
                "点击「下载官方仓库」自动获取最新的 llama.cpp，或添加一个已经 clone 的仓库，就能查看同步状态并一键编译。",
                action_widget,
            )
        )
        suggestion = Path.home() / "llama.cpp"
        if suggestion.is_dir():
            card = widgets.card()
            card.layout().addWidget(widgets.card_title(f"检测到 {suggestion}"))
            card.layout().addWidget(
                widgets.dim("可以直接把它加进来，面板会自动生成 ROCm / Vulkan / CPU 构建配置。")
            )
            card.layout().addWidget(
                widgets.button("添加这个仓库", "primary", lambda: self._add_path(str(suggestion))),
                0,
                Qt.AlignmentFlag.AlignLeft,
            )
            layout.addWidget(card)
        return widget

    def _repo_card(self, repo: dict) -> QWidget:
        card = widgets.card(spacing=12)
        layout = card.layout()

        head = QHBoxLayout()
        head.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(widgets.card_title(repo["name"]))
        titles.addWidget(widgets.dim(repo["path"], selectable=True))
        head.addLayout(titles, 1)
        text, kind = self._sync_state(repo)
        head.addWidget(widgets.pill(text, kind), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(
            widgets.button("获取更新", on_click=lambda: self._fetch(repo)),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        head.addWidget(self._repo_menu(repo), 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head)

        meta = QHBoxLayout()
        meta.setSpacing(8)
        meta.addWidget(widgets.pill(f"分支 {repo.get('branch') or '未知'}"))
        last = repo.get("last_fetch") or {}
        if last.get("head"):
            meta.addWidget(widgets.pill(f"HEAD {last['head']}"))
        if last.get("remote_head"):
            meta.addWidget(widgets.pill(f"远端 {last['remote_head']}"))
        meta.addWidget(widgets.dim(f"上次获取：{last.get('at_display') or '尚未获取'}"))
        if repo.get("pin"):
            meta.addWidget(widgets.pill(f"已锁定 {repo['pin'].get('value')}", "accent"))
        meta.addStretch(1)
        layout.addLayout(meta)

        dirty = last.get("dirty")
        if isinstance(dirty, int) and dirty > 0:
            layout.addWidget(
                widgets.label(
                    f"工作区有 {dirty} 个未提交修改，快进会被拒绝（不会动你的改动）",
                    "warnText",
                    wrap=True,
                )
            )

        if repo.get("pin"):
            row = QHBoxLayout()
            row.addWidget(widgets.dim("该仓库已锁定，不会跟随远端更新。"))
            row.addStretch(1)
            row.addWidget(widgets.button("解除锁定", "flat", lambda: self._unpin(repo)))
            layout.addLayout(row)

        layout.addWidget(widgets.hline())
        layout.addWidget(self._profiles_block(repo))
        return card

    def _profiles_block(self, repo: dict) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        head = QHBoxLayout()
        head.addWidget(widgets.heading("构建配置"))
        head.addStretch(1)
        head.addWidget(widgets.button("新建", "flat", lambda: self._edit_profile(repo, None)))
        layout.addLayout(head)

        profiles = self.cfg.profiles_of(repo["id"])
        if not profiles:
            layout.addWidget(widgets.dim("还没有构建配置。"))
            return widget
        for profile in profiles:
            layout.addWidget(self._profile_row(repo, profile))
        return widget

    def _profile_row(self, repo: dict, profile: dict) -> QWidget:
        backend = profile.get("backend", "cpu")
        text, kind = BACKEND_PILL.get(backend, (backend, "neutral"))
        last = profile.get("last_build") or {}
        subtitle = profile.get("build_dir", "")
        if last.get("result") == "ok":
            subtitle += f" · 上次成功 {str(last.get('at', ''))[:10]}"
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(10)
        layout.addWidget(widgets.pill(text, kind), 0, Qt.AlignmentFlag.AlignVCenter)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(widgets.label(profile["name"], "rowTitle"))
        titles.addWidget(widgets.dim(subtitle, wrap=True))
        layout.addLayout(titles, 1)
        layout.addWidget(
            widgets.button("编译并安装", "primary", lambda: self._build(repo, profile)),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        layout.addWidget(
            widgets.button("编辑", "flat", lambda: self._edit_profile(repo, profile)),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        layout.addWidget(
            widgets.button("删除", "flat", lambda: self._delete_profile(repo, profile)),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        return widget

    def _repo_menu(self, repo: dict):
        menu = QMenu(self)
        last = repo.get("last_fetch") or {}

        action_ff = menu.addAction("快进到远端")
        action_ff.setEnabled(bool(last.get("behind")) and not repo.get("pin"))
        action_ff.triggered.connect(lambda: self._fast_forward(repo))

        action_ref = menu.addAction("切换到 tag / commit…")
        action_ref.triggered.connect(lambda: self._choose_ref(repo))

        action_rb = menu.addAction("回滚到上次更新前")
        action_rb.setEnabled(bool(last.get("prev_head")))
        action_rb.triggered.connect(lambda: self._rollback(repo))

        action_open = menu.addAction("在文件管理器中打开")
        action_open.triggered.connect(lambda: self._open_folder(repo["path"]))

        menu.addSeparator()
        action_rm = menu.addAction("移除仓库")
        action_rm.triggered.connect(lambda: self._remove_repo(repo))

        button = widgets.button("⋯", "menu", tooltip="更多操作")
        button.setMenu(menu)
        return button

    # -- sync -------------------------------------------------------------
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
        if not dialogs.confirm(self.win, f"更新到 {upstream}", body, accept_label="快进"):
            return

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
            if not ok:
                raise RuntimeError(output.splitlines()[-1] if output else "快进失败")

        self.win.tasks.submit(job, work)

    def _rollback(self, repo: dict) -> None:
        last = repo.get("last_fetch") or {}
        commit = last.get("prev_head")
        if not commit:
            return
        if not dialogs.confirm(
            self.win,
            f"回滚到 {commit[:9]}",
            "会丢弃工作区里未提交的修改，并重置到该提交。",
            accept_label="回滚",
            destructive=True,
        ):
            return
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
            if not ok:
                raise RuntimeError(output)

        self.win.tasks.submit(job, work)

    def _choose_ref(self, repo: dict) -> None:
        tags = gitrepo.tags(repo["path"], 60)
        dialog = dialogs.RefDialog(self.win, tags)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        ref = dialog.result_ref
        if not ref:
            return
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

        self.win.tasks.submit(job, work)

    def _unpin(self, repo: dict) -> None:
        job = Job("checkout", f"解除锁定 · {repo['name']}")

        def work(j: Job) -> None:
            ok, output = gitrepo.checkout(repo["path"], repo["branch"])
            j.add_line(output or "已切回分支")
            if not ok:
                raise RuntimeError(output)
            repo["pin"] = None
            self.cfg.save()

        self.win.tasks.submit(job, work)

    # -- add / remove -----------------------------------------------------
    def _add_repo(self) -> None:
        path = dialogs.pick_folder(self.win, "选择 llama.cpp 仓库")
        if path:
            self._add_path(path)

    def _register_path(
        self,
        path: str,
        validation: dict | None = None,
        env_info: dict | None = None,
    ) -> tuple[dict | None, list[dict], dict]:
        info = validation or gitrepo.validate(path)
        if not info["ok"]:
            return None, [], info
        root = info["root"]
        for repo in self.cfg.repos:
            if repo["path"] == root:
                return None, [], {**info, "duplicate": True}
        repo = {
            "id": config.new_id("rp"),
            "name": Path(root).name or root,
            "path": root,
            "remote": info.get("remote") or "origin",
            "branch": info.get("branch") or "master",
            "pin": None,
            "last_fetch": None,
        }
        state = gitrepo.state(root, repo["remote"], repo["branch"])
        at, display = _stamp()
        repo["last_fetch"] = {
            "at": at,
            "at_display": display,
            "result": "ok",
            "head": state["head"],
            "remote_head": state.get("remote_head", ""),
            "upstream": state.get("upstream", ""),
            "ahead": state["ahead"],
            "behind": state["behind"],
            "dirty": state["dirty"],
        }
        self.cfg.insert("repos", repo)
        profiles = builder.default_profiles(repo, env_info or self.win.info)
        for profile in profiles:
            profile["repo_id"] = repo["id"]
            self.cfg.insert("profiles", profile)
        return repo, profiles, info

    def _add_path(self, path: str) -> None:
        self.win.refresh_toolchain_info()
        info = gitrepo.validate(path)
        if not info["ok"]:
            dialogs.alert(self.win, "无法添加", info.get("error", "未知错误"), "error")
            return
        root = info["root"]
        if any(repo["path"] == root for repo in self.cfg.repos):
            dialogs.alert(self.win, "已经添加过了", root, "info")
            return
        repo, profiles, _info = self._register_path(root, info)
        self.cfg.save()
        self.refresh()
        self.win.toast(f"已添加，生成了 {len(profiles)} 个构建配置")
        if _info.get("warnings"):
            dialogs.alert(self.win, "已添加，但有警告", "\n".join(_info["warnings"]), "warning")

    def _download_official(self) -> None:
        self.win.refresh_toolchain_info()
        missing = toolchain.missing(["git"], self.win.info)
        install_ids: list[str] = []
        if missing:
            entry = missing[0]
            if not entry["installable"]:
                dialogs.alert(self.win, "缺少 Git", entry["detail"], "warning")
                return
            if entry.get("state") == toolchain.STATE_BROKEN:
                reason = entry.get("missing_detail") or "可用性检测未通过"
                body = (
                    f"下载 llama.cpp 仓库需要 Git，但当前安装不完整或不可用（{reason}）。\n\n"
                    "将先清理残余文件再完整重新安装 Git"
                    + ("（需要管理员权限）" if entry["admin"] else "（无需管理员权限）")
                    + "，完成后自动继续下载官方仓库。"
                )
                label = "清理重装 Git 并继续"
            else:
                body = (
                    "下载 llama.cpp 仓库需要 Git，当前尚未安装。\n\n"
                    f"• Git：{entry['size']}"
                    + ("，需要管理员权限" if entry["admin"] else "，无需管理员权限")
                    + "\n\n是否自动安装 Git 并继续下载官方仓库？"
                )
                label = "安装 Git 并继续"
            if not dialogs.confirm(self.win, "缺少 Git", body, accept_label=label):
                return
            install_ids = ["git"]
        target = gitrepo.default_clone_path()
        body = (
            f"将官方 llama.cpp 仓库克隆到：\n{target}\n\n"
            "使用浅克隆（--depth 1）只下载最新版本，之后可在仓库卡片上「获取更新」。\n"
            "下载完成后会自动添加到面板，并生成可用的构建配置。"
        )
        if not dialogs.confirm(self.win, "下载官方 llama.cpp 仓库", body, accept_label="开始下载"):
            return
        job = Job("clone", "下载官方仓库")

        def work(j: Job) -> None:
            info = detect.detect(force=True)
            if install_ids:
                j.add_line("下载仓库需要 Git，先安装 Git…")
                info = toolchain.install_and_verify(j, install_ids, info)
            j.result["info"] = info
            j.add_line(f"克隆 {gitrepo.OFFICIAL_REPO_URL} 到 {target} …")
            rc = run_command(
                j,
                gitrepo.clone_command(gitrepo.OFFICIAL_REPO_URL, target),
                env=gitrepo.git_env(),
            )
            if rc != 0:
                raise RuntimeError("git clone 失败，请查看日志中的网络或代理错误")
            repo, profiles, reg_info = self._register_path(str(target), env_info=info)
            if repo is None:
                raise RuntimeError(reg_info.get("error") or "克隆完成但无法添加到面板")
            self.cfg.save()
            j.result["repo_id"] = repo["id"]
            j.add_line(f"已添加仓库 {repo['name']}，生成了 {len(profiles)} 个构建配置。")

        self.win.tasks.submit(job, work)
        self.win.toast("已开始下载官方仓库")

    def _remove_repo(self, repo: dict) -> None:
        if not dialogs.confirm(
            self.win,
            f"移除仓库「{repo['name']}」",
            "只从面板移除，不会删除磁盘上的文件；对应的构建配置会一起移除。",
            accept_label="移除",
            destructive=True,
        ):
            return
        for profile in list(self.cfg.profiles_of(repo["id"])):
            self.cfg.remove("profiles", profile["id"])
        self.cfg.remove("repos", repo["id"])
        self.cfg.save()
        self.refresh()
        self.win.toast("仓库已移除（已安装的版本会保留）")

    def _open_folder(self, path: str) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # -- build profiles ---------------------------------------------------
    def _edit_profile(self, repo: dict, profile: dict | None) -> None:
        dialog = dialogs.ProfileDialog(self.win, repo, profile, self.win.info)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.result_data:
            return
        data = dict(dialog.result_data)
        if profile is None:
            data["id"] = config.new_id("pf")
            self.cfg.insert("profiles", data)
        else:
            profile.update(data)
        self.cfg.save()
        self.refresh()

    def _delete_profile(self, repo: dict, profile: dict) -> None:
        if not dialogs.confirm(
            self.win,
            f"删除构建配置「{profile['name']}」",
            "不会删除构建目录和已安装的版本。",
            accept_label="删除",
            destructive=True,
        ):
            return
        self.cfg.remove("profiles", profile["id"])
        self.cfg.save()
        self.refresh()

    def _build(self, repo: dict, profile: dict) -> None:
        self.win.refresh_toolchain_info()
        missing = toolchain.missing_for_profile(profile, self.win.info)
        install_ids: list[str] = []
        if missing:
            blocked = [entry for entry in missing if not entry.get("installable")]
            if blocked:
                body = "\n".join(
                    f"• {entry['label']}：{entry.get('install_hint') or entry['detail']}" for entry in blocked
                )
                dialogs.alert(self.win, "缺少编译工具", body, "warning")
                return
            lines = []
            for entry in missing:
                if entry.get("state") == toolchain.STATE_BROKEN:
                    reason = entry.get("missing_detail") or "可用性检测未通过"
                    lines.append(
                        f"• {entry['label']}：检测到不完整或不可用的安装（{reason}），"
                        "将先清理残余文件再完整重装"
                        + ("（需要管理员权限）" if entry["admin"] else "（无需管理员权限）")
                    )
                else:
                    lines.append(
                        f"• {entry['label']}：{entry['size']}"
                        + ("，需要管理员权限" if entry["admin"] else "，无需管理员权限")
                    )
            body = (
                f"编译「{profile['name']}」需要以下工具，当前缺失或不可用：\n\n"
                + "\n".join(lines)
                + "\n\n确认后将自动安装/重装并验证可用性，完成后自动继续编译。"
            )
            if not dialogs.confirm(self.win, "缺少编译工具", body, accept_label="安装并继续"):
                return
            install_ids = [entry["id"] for entry in missing]
        job = Job("build", f"编译 · {profile['name']}")

        def work(j: Job) -> None:
            info = detect.detect(force=True)
            if install_ids:
                labels = "、".join(entry["label"] for entry in missing)
                j.add_line(f"检测到缺少编译工具：{labels}")
                info = toolchain.install_and_verify(j, install_ids, info)
            j.result["info"] = info
            builder.build(j, self.cfg, profile, repo, info)

        self.win.tasks.submit(job, work)
        self.win.toast("已加入构建队列")
