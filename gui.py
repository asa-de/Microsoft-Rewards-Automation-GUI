from __future__ import annotations

import asyncio
import json
import random
import re
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional

from PyQt6 import QtCore, QtGui, QtWidgets
from html import escape as html_escape

# 依赖于 main.py 中的逻辑函数与常量
from main import (
    USER_AGENTS,
    SEARCH_CONFIG,
    compute_remaining_searches,
    fetch_rewards_userinfo,
    generate_random_query,
    _perform_bing_search_like_human,
    _goto_bing_search,
    _is_bing_search_page,
    _maybe_human_scroll,
    _maybe_click_one_result,
    get_cookie_files,
    _get_exe_dir,
    _get_bundle_dir,
    _format_console_dashboard,
    BROWSER_CHANNEL,
    DOMCONTENTLOADED,
    load_auth_state,
    resolve_account_identity,
    save_account_session,
    is_rewards_probe_page,
    dedupe_account_files,
    read_account_meta,
)
from activities import claim_available_rewards, complete_daily_activities
from adb_bing import complete_bing_app_checkin, list_devices, resolve_adb_path

# Playwright 异步 API（用于浏览器自动化）
from playwright.async_api import async_playwright


class DashboardWidget(QtWidgets.QFrame):
    """结构化仪表盘组件，使用卡片式布局显示等级、积分和进度"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.setStyleSheet("""
            DashboardWidget {
                background-color: #1a1a1a;
                border: 1px solid #333;
                border-radius: 8px;
            }
        """)
        self._build_ui()
    
    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        
        # 顶部时间信息卡片
        time_card = self._create_card()
        time_layout = QtWidgets.QHBoxLayout(time_card)
        time_layout.setContentsMargins(10, 8, 10, 8)
        self.lbl_time = QtWidgets.QLabel("当前时间: --:--:--")
        self.lbl_time.setStyleSheet("font-size: 12px; color: #aaa;")
        time_layout.addWidget(self.lbl_time)
        time_layout.addStretch()
        layout.addWidget(time_card)
        
        # 账户信息卡片
        account_card = self._create_card()
        account_layout = QtWidgets.QGridLayout(account_card)
        account_layout.setContentsMargins(10, 10, 10, 10)
        account_layout.setSpacing(8)
        
        # 等级
        lbl_level_title = QtWidgets.QLabel("等级:")
        lbl_level_title.setStyleSheet("font-weight: bold; color: #e0e0e0;")
        self.lbl_level = QtWidgets.QLabel("--")
        self.lbl_level.setStyleSheet("font-size: 14px; color: #1a73e8;")
        
        # 总积分
        lbl_points_title = QtWidgets.QLabel("总积分:")
        lbl_points_title.setStyleSheet("font-weight: bold; color: #e0e0e0;")
        self.lbl_points = QtWidgets.QLabel("--")
        self.lbl_points.setStyleSheet("font-size: 16px; font-weight: bold; color: #34a853;")
        
        account_layout.addWidget(lbl_level_title, 0, 0)
        account_layout.addWidget(self.lbl_level, 0, 1)
        account_layout.addWidget(lbl_points_title, 0, 2)
        account_layout.addWidget(self.lbl_points, 0, 3)
        account_layout.setColumnStretch(1, 1)
        account_layout.setColumnStretch(3, 1)
        layout.addWidget(account_card)
        
        # 今日进度：连续打卡来源 + 积分
        progress_card = self._create_card()
        progress_layout = QtWidgets.QVBoxLayout(progress_card)
        progress_layout.setContentsMargins(10, 10, 10, 10)
        progress_layout.setSpacing(8)

        lbl_src_title = QtWidgets.QLabel("来源（连续打卡）")
        lbl_src_title.setStyleSheet("font-weight: bold; font-size: 13px; color: #e0e0e0;")
        progress_layout.addWidget(lbl_src_title)

        stamps_row = QtWidgets.QHBoxLayout()
        lbl_stamps_title = QtWidgets.QLabel("印章:")
        lbl_stamps_title.setStyleSheet("font-weight: bold; color: #e0e0e0;")
        self.lbl_stamps = QtWidgets.QLabel("-- / --")
        self.lbl_stamps.setStyleSheet("font-size: 12px; color: #f0c36d;")
        self.lbl_stamp_reward = QtWidgets.QLabel("")
        self.lbl_stamp_reward.setStyleSheet("font-size: 12px; color: #aaa;")
        stamps_row.addWidget(lbl_stamps_title)
        stamps_row.addWidget(self.lbl_stamps)
        stamps_row.addWidget(self.lbl_stamp_reward, 1)
        progress_layout.addLayout(stamps_row)

        self.streak_grid = QtWidgets.QGridLayout()
        self.streak_grid.setHorizontalSpacing(8)
        self.streak_grid.setVerticalSpacing(4)
        self.streak_labels: dict[str, tuple] = {}
        streak_defs = [
            ("bing_search", "搜索"),
            ("daily_activity", "活动"),
            ("edge", "Edge"),
            ("bing_app", "应用"),
        ]
        for row, (sid, name) in enumerate(streak_defs):
            name_lbl = QtWidgets.QLabel(name)
            name_lbl.setStyleSheet("color: #cfcfcf; font-size: 12px;")
            day_lbl = QtWidgets.QLabel("第--/--天")
            day_lbl.setStyleSheet("color: #aaa; font-size: 12px;")
            goal_lbl = QtWidgets.QLabel("--/--")
            goal_lbl.setStyleSheet("color: #8ab4f8; font-size: 12px;")
            self.streak_grid.addWidget(name_lbl, row, 0)
            self.streak_grid.addWidget(day_lbl, row, 1)
            self.streak_grid.addWidget(goal_lbl, row, 2)
            self.streak_labels[sid] = (name_lbl, day_lbl, goal_lbl)
        self.streak_grid.setColumnStretch(1, 1)
        self.streak_grid.setColumnStretch(2, 1)
        progress_layout.addLayout(self.streak_grid)

        points_row = QtWidgets.QHBoxLayout()
        lbl_points_today_title = QtWidgets.QLabel("积分:")
        lbl_points_today_title.setStyleSheet("font-weight: bold; color: #e0e0e0;")
        self.lbl_today_points = QtWidgets.QLabel("-- / --")
        self.lbl_today_points.setStyleSheet("font-size: 13px; color: #aaa;")
        points_row.addWidget(lbl_points_today_title)
        points_row.addWidget(self.lbl_today_points, 1)
        progress_layout.addLayout(points_row)

        layout.addWidget(progress_card)
        layout.addStretch()
    
    def _create_card(self) -> QtWidgets.QFrame:
        """创建一个卡片样式的容器"""
        card = QtWidgets.QFrame()
        card.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        card.setStyleSheet("""
            QFrame {
                background-color: #2d2d2d;
                border: 1px solid #404040;
                border-radius: 6px;
            }
        """)
        return card
    
    def update_data(self, data: dict):
        """更新仪表盘显示数据"""
        if not data:
            self.clear()
            return
        
        # 时间信息
        self.lbl_time.setText(f"当前时间: {data.get('time', '--:--:--')}")
        
        # 账户信息
        self.lbl_level.setText(data.get('level', '--'))
        self.lbl_points.setText(str(data.get('total_points', '--')))
        
        # 印章奖励
        stamps = data.get("stamps") if isinstance(data.get("stamps"), dict) else {}
        sc = stamps.get("current")
        st = stamps.get("total")
        sr = stamps.get("reward")
        if isinstance(sc, int) and isinstance(st, int) and st > 0:
            self.lbl_stamps.setText(f"{sc} / {st}")
        elif isinstance(st, int) and st > 0:
            self.lbl_stamps.setText(f"-- / {st}")
        else:
            self.lbl_stamps.setText("-- / --")
        if isinstance(sr, int) and sr > 0:
            self.lbl_stamp_reward.setText(f"奖励 {sr:,}")
        else:
            self.lbl_stamp_reward.setText("")

        # 连续打卡来源
        streaks = data.get("streaks") or []
        by_id = {str(s.get("id")): s for s in streaks if isinstance(s, dict)}
        for sid, (_name_lbl, day_lbl, goal_lbl) in self.streak_labels.items():
            s = by_id.get(sid) or {}
            day = s.get("day")
            day_total = s.get("day_total")
            gcur = s.get("goal_cur")
            gmax = s.get("goal_max")
            if isinstance(day, int) and isinstance(day_total, int) and day_total > 0:
                day_lbl.setText(f"第{day}/{day_total}天")
            else:
                day_lbl.setText("第--/--天")
            if isinstance(gcur, int) and isinstance(gmax, int) and gmax > 0:
                goal_lbl.setText(f"{gcur}/{gmax}")
                goal_lbl.setStyleSheet(
                    "color: #81c995; font-size: 12px;" if gcur >= gmax else "color: #8ab4f8; font-size: 12px;"
                )
            else:
                goal_lbl.setText("--/--")
                goal_lbl.setStyleSheet("color: #8ab4f8; font-size: 12px;")

        pc_cur = int(data.get("pc_current", 0) or 0)
        pc_max = int(data.get("pc_max", 0) or 0)
        self.lbl_today_points.setText(f"{pc_cur} / {pc_max}" if pc_max or pc_cur else "-- / --")
    
    def clear(self):
        """清空仪表盘"""
        self.lbl_time.setText("当前时间: --:--:--")
        self.lbl_level.setText("--")
        self.lbl_points.setText("--")
        self.lbl_stamps.setText("-- / --")
        self.lbl_stamp_reward.setText("")
        for _name_lbl, day_lbl, goal_lbl in self.streak_labels.values():
            day_lbl.setText("第--/--天")
            goal_lbl.setText("--/--")
            goal_lbl.setStyleSheet("color: #8ab4f8; font-size: 12px;")
        self.lbl_today_points.setText("-- / --")


class RewardsGUI(QtWidgets.QMainWindow):
    # 跨线程 UI 更新信号
    log_signal = QtCore.pyqtSignal(str, str)           # (message, level)
    status_signal = QtCore.pyqtSignal(str, str)        # (text, color)
    dashboard_signal = QtCore.pyqtSignal(dict, object)  # (dashboard data dict, account_name)
    refresh_accounts_signal = QtCore.pyqtSignal()      # 刷新账号列表
    refresh_state_signal = QtCore.pyqtSignal(str)      # (账号名) 该账号刷新状态变化
    session_state_signal = QtCore.pyqtSignal(str, bool, str)  # (账号, api是否可用, 说明)


    def __init__(self):
        super().__init__()
        self.setWindowTitle("My QQ952904514")
        self.resize(1100, 700)

        # 设置窗口左上角标题图标（支持源码运行与打包运行的资源路径）
        try:
            icon_candidates = [
                _get_exe_dir() / "Assets" / "ico.png",
                _get_bundle_dir() / "Assets" / "ico.png",
            ]
            for icon_path in icon_candidates:
                if icon_path.exists():
                    self.setWindowIcon(QtGui.QIcon(str(icon_path)))
                    break
        except Exception:
            pass

        # 运行状态
        self.is_running: bool = False
        self.running_tasks: Dict[str, threading.Thread] = {}
        self.task_stop_flags: Dict[str, bool] = {}
        self.account_status: Dict[str, str] = {}
        # 各账号对应的最新仪表盘数据
        self.dashboard_texts: Dict[str, dict] = {}
        # 正在后台拉取仪表盘的账号，避免重复启动浏览器
        self._dashboard_fetching: set[str] = set()
        # 拉取期间又被手动刷新：等当前这轮结束后再补拉一次
        self._dashboard_refetch: set[str] = set()
        # 手动刷新尚未出结果的账号（按账号独立，互不阻塞）
        self._refresh_pending: set[str] = set()
        # 页面抓取也拿不到可用会话时，才标「需重新登录」
        self._session_invalid: set[str] = set()
        self._session_invalid_reason: Dict[str, str] = {}

        # 配置与设备选择
        self.config_path = Path("Assets/config.json")
        self.cookies_dir = Path("Assets/cookies")
        # old GUI 默认非无头运行，这里与旧版保持一致
        self.headless_mode = False
        self.enable_daily_activities = True
        self.enable_auto_claim = True
        self.enable_adb_bing_app = True

        # 选中账号
        self.selected_cookie: Optional[Path] = None
        self._prefer_account_on_refresh: Optional[str] = None

        self._build_ui()
        self._connect_signals()
        # 仪表盘显示刷新定时器（仅刷新界面显示，不改变任务逻辑），0.1 秒一次
        self.dashboard_timer = QtCore.QTimer(self)
        self.dashboard_timer.setInterval(100)
        self.dashboard_timer.timeout.connect(self._show_dashboard_for_selected)
        self.dashboard_timer.start()
        self.adb_timer = QtCore.QTimer(self)
        self.adb_timer.setInterval(3000)
        self.adb_timer.timeout.connect(self._refresh_adb_device_status)
        self.adb_timer.start()
        self.load_config()
        self.refresh_accounts()
        self._refresh_adb_device_status()

    # region UI 构建
    def _build_ui(self):
        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # 顶部选项区
        opts = QtWidgets.QHBoxLayout()
        self.cb_headless = QtWidgets.QCheckBox("后台模式")
        # 默认关闭无头模式，与旧版保持一致；加载配置后会覆盖
        self.cb_headless.setChecked(False)
        self.cb_daily = QtWidgets.QCheckBox("每日活动")
        self.cb_daily.setChecked(True)
        self.cb_daily.setToolTip("自动完成首页「每日任务/每日活动」+ 赚取页「日常任务」（仅对应分区内带积分卡片）；拼图类只需打开")
        self.cb_claim = QtWidgets.QCheckBox("自动领取")
        self.cb_claim.setChecked(True)
        self.cb_claim.setToolTip("自动点击仪表盘“可领取/领取”")
        self.cb_adb_app = QtWidgets.QCheckBox("应用签到(ADB)")
        self.cb_adb_app.setChecked(True)
        self.cb_adb_app.setToolTip(
            "真机必应：切换到当前账号（需已在 App 预登录）并点击「签入」；需开启 USB 调试（安全设置）"
        )
        self.lbl_adb_device = QtWidgets.QLabel("手机: 检测中…")
        self.lbl_adb_device.setToolTip("ADB 设备连接状态（约每 3 秒刷新）")
        self.lbl_adb_device.setMinimumWidth(180)
        opts.addWidget(self.cb_headless)
        opts.addWidget(self.cb_daily)
        opts.addWidget(self.cb_claim)
        opts.addWidget(self.cb_adb_app)
        opts.addWidget(self.lbl_adb_device)
        opts.addStretch(1)

        # 按钮区
        self.btn_refresh = QtWidgets.QPushButton("刷新账号")
        self.btn_refresh.setToolTip("重新读取账号列表，并只刷新当前选中账号的面板数据")
        self.btn_add_account = QtWidgets.QPushButton("添加账号")
        self.btn_add_account.setToolTip("在弹出的浏览器中完成登录后自动保存")
        self.btn_delete_account = QtWidgets.QPushButton("删除账号")
        self.btn_start = QtWidgets.QPushButton("开始 (单账号)")
        self.btn_batch = QtWidgets.QPushButton("批量开始 (全部账号)")
        self.btn_stop = QtWidgets.QPushButton("停止当前")
        self.btn_stop_all = QtWidgets.QPushButton("全部停止")
        opts.addWidget(self.btn_refresh)
        opts.addWidget(self.btn_add_account)
        opts.addWidget(self.btn_delete_account)
        opts.addWidget(self.btn_start)
        opts.addWidget(self.btn_batch)
        opts.addWidget(self.btn_stop)
        opts.addWidget(self.btn_stop_all)

        layout.addLayout(opts)

        # 中间分栏：左侧账号列表，右侧仪表板与日志
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        layout.addWidget(splitter, 1)

        left = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)

        self.accounts_list = QtWidgets.QListWidget()
        self.accounts_list.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.accounts_list.currentItemChanged.connect(self._on_account_selection_changed)
        left_layout.addWidget(QtWidgets.QLabel("账号列表"))
        left_layout.addWidget(self.accounts_list, 1)

        splitter.addWidget(left)

        right = QtWidgets.QWidget()
        right_layout = QtWidgets.QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)

        # 使用结构化仪表盘组件替代 QTextEdit
        self.dashboard = DashboardWidget()
        self.dashboard.setMinimumHeight(280)
        self.log_view = QtWidgets.QTextEdit()
        self.log_view.setReadOnly(True)
        self.btn_clear_log = QtWidgets.QPushButton("清空日志")

        right_layout.addWidget(QtWidgets.QLabel("仪表板"))
        right_layout.addWidget(self.dashboard)

        log_header = QtWidgets.QHBoxLayout()
        log_header.setContentsMargins(0, 0, 0, 0)
        log_header.setSpacing(6)
        log_header.addWidget(QtWidgets.QLabel("日志"))
        log_header.addStretch(1)
        log_header.addWidget(self.btn_clear_log)
        right_layout.addLayout(log_header)
        right_layout.addWidget(self.log_view, 1)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)

        # 状态栏（默认隐藏，移除左下角日志展示）
        self.status_bar = QtWidgets.QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.hide()

        # 初始按钮状态（未运行）
        self._set_buttons_enabled(idle=True)

    def _connect_signals(self):
        # 自定义信号
        self.log_signal.connect(self.log)
        self.status_signal.connect(self.update_status)
        self.dashboard_signal.connect(self._update_dashboard_data)
        self.refresh_accounts_signal.connect(self.refresh_accounts)
        self.refresh_state_signal.connect(self._on_account_refresh_state)
        self.session_state_signal.connect(self._on_account_session_state)
        
        # UI 控件事件
        self.cb_headless.toggled.connect(self._on_headless_changed)
        self.cb_daily.toggled.connect(self._on_task_options_changed)
        self.cb_claim.toggled.connect(self._on_task_options_changed)
        self.cb_adb_app.toggled.connect(self._on_task_options_changed)
        self.btn_refresh.clicked.connect(lambda: self.refresh_accounts(reload_dashboard=True))
        self.btn_add_account.clicked.connect(self.add_account)
        self.btn_delete_account.clicked.connect(self.delete_account)
        self.btn_start.clicked.connect(self.start_task)
        self.btn_batch.clicked.connect(self.start_batch_tasks)
        self.btn_stop.clicked.connect(self.stop_task)
        self.btn_stop_all.clicked.connect(self.stop_all_tasks)
        self.btn_clear_log.clicked.connect(self.clear_log)

    # endregion

    # region 添加账号（登录并保存 Cookie）
    def add_account(self):
        if self.is_running:
            self.log_signal.emit("任务运行中，无法添加账号", "WARN")
            return
        self.log_signal.emit("准备添加新账号...", "INFO")
        self._set_buttons_enabled(idle=False)
        
        # 在新线程中运行异步登录
        th = threading.Thread(target=self._run_add_account_thread, daemon=True)
        th.start()

    def _run_add_account_thread(self):
        try:
            asyncio.run(self._add_account_async())
        except Exception as e:
            self.log_signal.emit(f"添加账号流程异常: {e}", "ERROR")
        finally:
            self._set_buttons_enabled(idle=True)
            self.refresh_accounts_signal.emit()

    _AUTH_COOKIE_NAMES = {
        "MSPAuth",
        "MSPProf",
        "RPSSecAuth",
        "WLSSC",
        "__Host-MSAAUTH",
        "PPLState",
        "NAP",
        "_U",
    }

    def _is_login_host(self, url: str) -> bool:
        return any(
            host in (url or "")
            for host in (
                "login.live.com",
                "login.microsoftonline.com",
                "account.live.com",
                "login.microsoft.com",
            )
        )

    async def _active_pages(self, context, fallback_page):
        pages = []
        try:
            pages = [p for p in context.pages if not p.is_closed()]
        except Exception:
            pages = []
        if not pages and fallback_page is not None:
            try:
                if not fallback_page.is_closed():
                    pages = [fallback_page]
            except Exception:
                pass
        return pages

    async def _has_auth_cookies(self, context) -> bool:
        try:
            cookies = await context.cookies()
        except Exception:
            return False
        names = {c.get("name") for c in cookies}
        # 半登录常见只有 PPLState；要有更实质的会话 Cookie 才算可跳转 Rewards
        strong = names & {
            "MSPAuth",
            "MSPProf",
            "RPSSecAuth",
            "WLSSC",
            "__Host-MSAAUTH",
            "ANON",
        }
        return bool(strong)

    def _is_rewards_home_url(self, url: str) -> bool:
        u = url or ""
        if "rewards.bing.com" not in u:
            return False
        if self._is_login_host(u):
            return False
        # 仅排除明确未完成登录的入口；/about、/dashboard、/ 都视为已进入 Rewards
        if any(x in u for x in ("/signin", "/auth/login", "/auth/callback")):
            return False
        return True

    @staticmethod
    def _login_still_needs_credentials(body: str) -> bool:
        """仍在输邮箱/密码/验证码，此时不能强行跳 Rewards。"""
        b = body or ""
        return any(
            m in b
            for m in (
                "获取用于登录的代码",
                "发送验证码",
                "输入密码",
                "请输入密码",
                "Enter password",
                "Enter the code",
                "输入代码",
                "Email or phone",
                "输入电子邮件",
                "输入你的电子邮件",
                "验证你的身份",
            )
        )

    @staticmethod
    def _is_kmsi_prompt(body: str) -> bool:
        b = body or ""
        return ("保持登录" in b) or ("Stay signed in" in b) or ("保持登录状态" in b)

    async def _try_accept_kmsi(self, page) -> bool:
        """点掉「是否保持登录状态？」以免一直停在 login.live.com。"""
        for label in ("是", "Yes", "是的"):
            try:
                loc = page.get_by_role("button", name=label, exact=True)
                if await loc.count() > 0 and await loc.first.is_visible():
                    await loc.first.click(timeout=2000)
                    return True
            except Exception:
                continue
        try:
            clicked = await page.evaluate(
                """() => {
                  const nodes = [...document.querySelectorAll('button, input[type=submit], [role=button]')];
                  const hit = nodes.find((el) => /^(是|Yes|是的)$/i.test((el.innerText||el.value||'').trim()));
                  if (!hit) return false;
                  hit.click();
                  return true;
                }"""
            )
            return bool(clicked)
        except Exception:
            return False

    async def _page_body_text(self, page, limit: int = 1200) -> str:
        try:
            text = await page.evaluate(
                "() => (document.body && document.body.innerText) || ''"
            )
            return (text or "")[:limit]
        except Exception:
            return ""

    async def _page_looks_logged_in(self, page) -> bool:
        try:
            url = page.url or ""
        except Exception:
            return False
        if self._is_login_host(url) or "rewards.bing.com" not in url:
            return False
        # 仍停在显式登录入口时不算完成
        if "/signin" in url or "/auth/login" in url:
            return False

        checks = [
            'html[data-role-name="RewardsPortal"]',
            "#userPointsDetails",
            ".c-heading-2",
            "[data-bi-id='rewards-user-balance']",
            "me-rewards-user-points",
            "#balanceToolTipDiv",
        ]
        for sel in checks:
            try:
                if await page.query_selector(sel):
                    # RewardsPortal 壳在未登录错误页也会出现，还要看正文
                    if sel.startswith("html[data-role-name"):
                        break
                    return True
            except Exception:
                continue

        try:
            text = await self._page_body_text(page, 2000)
            if self._login_still_needs_credentials(text):
                return False
            markers = (
                "可用积分",
                "Available points",
                "每日任务",
                "Daily set",
                "Daily Set",
                "金牌会员",
                "银牌会员",
                "积分赚取",
                "可领取",
                "你的进度",
            )
            if any(k in text for k in markers):
                return True
            # 有「Microsoft Rewards」标题且出现较大积分数
            if "Microsoft Rewards" in (await page.title() or "") and re.search(
                r"\b\d{2,3}(?:,\d{3})+\b|\b\d{4,}\b", text or ""
            ):
                return True
        except Exception:
            pass
        return False

    async def _is_rewards_logged_in(self, page, context) -> bool:
        """综合 URL / DOM 判断是否已登录（不再依赖已废弃的 getuserinfo）。"""
        return await self._page_looks_logged_in(page)

    async def _add_account_async(self):
        """登录并保存cookie（异步版本）"""
        cookies_dir = _get_exe_dir() / "Assets" / "cookies"
        cookies_dir.mkdir(parents=True, exist_ok=True)
        
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                channel=BROWSER_CHANNEL,
                headless=False,
            )
            context = await browser.new_context()
            page = await context.new_page()
            
            try:
                self.log_signal.emit("正在打开 Bing Rewards 页面...", "INFO")
                await page.goto(
                    "https://rewards.bing.com/",
                    wait_until=DOMCONTENTLOADED,
                    timeout=60000,
                )
                
                self.log_signal.emit(
                    "请在弹出的浏览器中完成登录；若停在「保持登录？」请点「是」。"
                    "进入 Rewards 积分页后会自动保存 Cookie。",
                    "INFO",
                )

                deadline = time.time() + 1800  # 30 分钟
                logged_in = False
                stable_since = None
                last_status_log = 0.0
                last_rewards_nav = 0.0
                announced_ready = False

                while time.time() < deadline:
                    pages = await self._active_pages(context, page)
                    if not pages:
                        self.log_signal.emit("浏览器窗口已关闭，添加账号已取消", "WARN")
                        return

                    current = pages[-1]
                    urls = []
                    for pg in pages:
                        try:
                            urls.append(pg.url or "")
                        except Exception:
                            continue
                    status_url = urls[-1] if urls else ""

                    now = time.time()
                    if now - last_status_log >= 8:
                        self.log_signal.emit(f"等待登录中… 当前页面: {status_url or '(空白)'}", "INFO")
                        last_status_log = now

                    # 每轮都检查：任一页已是 Rewards 积分页即进入稳定计时（不要隔几秒才查，
                    # 否则未检查的轮次会把 page_ready 当成 False，计时被反复清零）。
                    page_ready = False
                    for pg in pages:
                        try:
                            pg_url = getattr(pg, "url", "") or ""
                        except Exception:
                            continue
                        if not self._is_rewards_home_url(pg_url):
                            continue
                        if await self._page_looks_logged_in(pg):
                            current = pg
                            page_ready = True
                            break

                    if page_ready:
                        if stable_since is None:
                            stable_since = now
                        if not announced_ready:
                            announced_ready = True
                            self.log_signal.emit(
                                "已进入 Rewards 且检测到积分页面，确认停留后保存 Cookie...",
                                "INFO",
                            )
                        if now - stable_since >= 3:
                            page = current
                            logged_in = True
                            break
                        await asyncio.sleep(0.5)
                        continue

                    # 尚未就绪：清稳定计时，必要时从登录后落点跳进 Rewards
                    announced_ready = False
                    stable_since = None

                    already_on_rewards = any(self._is_rewards_home_url(u) for u in urls)
                    has_auth = await self._has_auth_cookies(context)
                    if has_auth and (not already_on_rewards) and now - last_rewards_nav >= 8:
                        try:
                            body = await self._page_body_text(current, 1500)
                        except Exception:
                            body = ""
                        if self._login_still_needs_credentials(body):
                            await asyncio.sleep(1.0)
                            continue
                        if self._is_kmsi_prompt(body):
                            if await self._try_accept_kmsi(current):
                                self.log_signal.emit(
                                    "已点击「保持登录」，继续进入 Rewards…",
                                    "INFO",
                                )
                                await asyncio.sleep(1.5)
                        try:
                            self.log_signal.emit(
                                "已检测到登录会话，正在打开 Rewards 仪表盘…",
                                "INFO",
                            )
                            await current.goto(
                                "https://rewards.bing.com/dashboard",
                                wait_until=DOMCONTENTLOADED,
                                timeout=60000,
                            )
                        except Exception as e:
                            self.log_signal.emit(f"跳转 Rewards 失败: {e}", "WARN")
                        last_rewards_nav = now

                    await asyncio.sleep(1.0)

                if not logged_in:
                    self.log_signal.emit("登录超时或已取消", "WARN")
                    return

                self.log_signal.emit("正在保存当前浏览器登录 Cookie...", "INFO")
                # 保存前先进入 dashboard，并确认能读到可用积分（避免半登录落盘）
                try:
                    await page.goto(
                        "https://rewards.bing.com/dashboard",
                        wait_until=DOMCONTENTLOADED,
                        timeout=60000,
                    )
                    await page.wait_for_timeout(1500)
                except Exception:
                    pass

                if not await self._page_looks_logged_in(page):
                    self.log_signal.emit(
                        "登录未完成（仍在登录/选帐户页或读不到积分），未保存 Cookie。请完成登录后重试「添加账号」。",
                        "ERROR",
                    )
                    return

                try:
                    precheck = await fetch_rewards_userinfo(context, timeout_ms=20000, page=page)
                except Exception as e:
                    self.log_signal.emit(
                        f"登录会话校验失败，未保存 Cookie: {e}",
                        "ERROR",
                    )
                    return
                if not isinstance(precheck, dict) or precheck.get("_session_api_ok") is False:
                    warn = (
                        (precheck.get("_auth_warning") if isinstance(precheck, dict) else None)
                        or "页面读不到可用积分"
                    )
                    self.log_signal.emit(
                        f"登录会话无效，未保存 Cookie：{warn}",
                        "ERROR",
                    )
                    return

                account = await resolve_account_identity(page, context, cookies_dir=cookies_dir)
                if not account.get("email"):
                    self.log_signal.emit(
                        "未能自动识别邮箱，将尽量沿用已有账号文件名；建议确认登录账号是否正确",
                        "WARN",
                    )
                    # 无邮箱且无稳定指纹时，拒绝落到 account_时间戳 半成品
                    key = str(account.get("key") or "")
                    name = str(account.get("name") or "")
                    if (not key.startswith("email:") and not key.startswith("anon:")) or (
                        name.startswith("account_") and "@" not in name
                    ):
                        self.log_signal.emit(
                            "无法识别账号身份（无邮箱/无稳定 Cookie 指纹），未保存。请在登录完成后重试。",
                            "ERROR",
                        )
                        return

                cookie_file, removed = await save_account_session(context, cookies_dir, account)
                account_name = cookie_file.stem
                self.log_signal.emit(f"会话已保存: {account_name}", "SUCCESS")
                if removed:
                    names = ", ".join(p.stem for p in removed)
                    self.log_signal.emit(f"已合并同账号重复项: {names}", "INFO")
                self._prefer_account_on_refresh = account_name

                # 用保存前已校验过的面板数据直接渲染
                try:
                    userinfo_ok = precheck
                    stats = compute_remaining_searches(userinfo_ok, "windows")
                    remaining = stats.get("remaining_searches", 0)
                    self._render_dashboard(
                        account_name=account_name,
                        userinfo=userinfo_ok,
                        stats=stats,
                        status_text=f"剩余 {remaining} 次",
                    )
                    self.session_state_signal.emit(account_name, True, "")
                    self.log_signal.emit(f"已刷新账号面板: {account_name}", "SUCCESS")
                except Exception as e:
                    self.log_signal.emit(f"Cookie 已保存，但面板刷新失败: {e}", "WARN")
                    self.dashboard_texts.pop(account_name, None)
                
            except Exception as e:
                self.log_signal.emit(f"登录失败: {str(e)}", "ERROR")
            finally:
                try:
                    await browser.close()
                except Exception:
                    pass


    # region 删除账号
    def delete_account(self):
        item = self.accounts_list.currentItem()
        if not item:
            self.log_signal.emit("请先选择要删除的账号", "WARN")
            return

        cookie_path = Path(item.data(QtCore.Qt.ItemDataRole.UserRole))
        account = cookie_path.stem

        # 若有运行中的任务，先提醒并尝试停止
        running = [k for k in list(self.running_tasks.keys()) if k.startswith(account + "_")]
        if running:
            ret = QtWidgets.QMessageBox.warning(
                self,
                "删除账号",
                f"账号 {account} 正在运行任务，删除前会先停止这些任务。是否继续？",
                QtWidgets.QMessageBox.StandardButton.Ok,
                QtWidgets.QMessageBox.StandardButton.Cancel,
            )
            if ret != QtWidgets.QMessageBox.StandardButton.Ok:
                return
            for name in running:
                self.task_stop_flags[name] = True

        confirm = QtWidgets.QMessageBox.question(
            self,
            "删除账号",
            f"确定删除账号 {account} 的 Cookie 文件吗？\n{cookie_path}",
            QtWidgets.QMessageBox.StandardButton.Ok,
            QtWidgets.QMessageBox.StandardButton.Cancel,
        )
        if confirm != QtWidgets.QMessageBox.StandardButton.Ok:
            return

        try:
            if cookie_path.exists():
                cookie_path.unlink()
            self.account_status.pop(account, None)
            self._session_invalid.discard(account)
            self._session_invalid_reason.pop(account, None)
            self.log_signal.emit(f"账号 {account} 已删除。", "SUCCESS")
        except Exception as e:
            self.log_signal.emit(f"删除账号失败: {e}", "ERROR")
            return

        self.refresh_accounts()
    # endregion

    # region 配置
    def load_config(self):
        try:
            if self.config_path.exists():
                cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
                self.headless_mode = bool(cfg.get("headless", True))
                self.cb_headless.setChecked(self.headless_mode)
                self.enable_daily_activities = bool(cfg.get("daily_activities", True))
                self.enable_auto_claim = bool(cfg.get("auto_claim", True))
                self.enable_adb_bing_app = bool(cfg.get("adb_bing_app", True))
                self.cb_daily.setChecked(self.enable_daily_activities)
                self.cb_claim.setChecked(self.enable_auto_claim)
                self.cb_adb_app.setChecked(self.enable_adb_bing_app)
        except Exception as e:
            self.log_signal.emit(f"读取配置失败: {e}", "ERROR")

    def save_config(self):
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            cfg = {
                "headless": self.headless_mode,
                "daily_activities": self.enable_daily_activities,
                "auto_claim": self.enable_auto_claim,
                "adb_bing_app": self.enable_adb_bing_app,
            }
            self.config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            self.log_signal.emit(f"保存配置失败: {e}", "ERROR")

    # endregion

    # region 账号列表
    def refresh_accounts(self, reload_dashboard: bool = False):
        prev = self._prefer_account_on_refresh or self._current_selected_account()
        self._prefer_account_on_refresh = None

        # 启动/刷新时顺带清理历史重复账号文件
        try:
            deduped = dedupe_account_files(_get_exe_dir() / "Assets" / "cookies")
            for keep, removed in deduped:
                self.log_signal.emit(
                    f"已去重账号 {keep.stem}，删除重复: {', '.join(p.stem for p in removed)}",
                    "INFO",
                )
        except Exception:
            pass

        try:
            # 与原始逻辑保持一致：内部自动从可写目录/资源目录查找
            files = get_cookie_files()
        except Exception:
            files = sorted(self.cookies_dir.glob("*.json"))

        # 手动刷新：只刷新当前选中（或偏好）账号，不联动其它账号
        refresh_target: Optional[tuple[str, Path]] = None
        if reload_dashboard and prev:
            for f in files:
                if f.stem == prev:
                    name = f.stem
                    self.dashboard_texts.pop(name, None)
                    self._refresh_pending.add(name)
                    if name in self._dashboard_fetching:
                        self._dashboard_refetch.add(name)
                    else:
                        refresh_target = (name, f)
                    break

        self.accounts_list.clear()
        selected_row = 0
        for idx, f in enumerate(files):
            # 统一计算/同步状态
            meta = read_account_meta(f)
            label = str(meta.get("name") or f.stem)
            self._recompute_account_status(f.stem)
            status = self.account_status.get(f.stem) or "空闲"

            item = QtWidgets.QListWidgetItem(label)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, str(f))
            item.setData(QtCore.Qt.ItemDataRole.UserRole + 1, f.stem)
            item.setData(QtCore.Qt.ItemDataRole.UserRole + 2, label)  # 原始显示名
            self._decorate_account_item(item, f.stem, status=status, meta=meta)
            self.accounts_list.addItem(item)
            if prev and (f.stem == prev or label == prev):
                selected_row = idx

        if self.accounts_list.count() > 0:
            self.accounts_list.setCurrentRow(selected_row)

        if reload_dashboard:
            if refresh_target is not None:
                name, path = refresh_target
                self._ensure_dashboard_for_account(name, path, force=True)
                if (
                    name in self._refresh_pending
                    and name not in self._dashboard_fetching
                    and name not in self._dashboard_refetch
                ):
                    self._refresh_pending.discard(name)
                self.refresh_state_signal.emit(name)
            elif prev:
                self.log_signal.emit(f"未找到账号文件，无法刷新: {prev}", "WARN")
            else:
                self.log_signal.emit("请先选择一个账号再刷新", "WARN")
            self._sync_refresh_button()
        else:
            # 非手动刷新：只保证当前选中账号有面板数据
            item = self.accounts_list.currentItem()
            if item:
                cookie_path = Path(item.data(QtCore.Qt.ItemDataRole.UserRole))
                self._ensure_dashboard_for_account(cookie_path.stem, cookie_path)
            self._sync_refresh_button()

    # endregion

    # region 日志/状态/仪表板
    def log(self, message: str, level: str = "INFO"):
        ts = time.strftime("%H:%M:%S")
        color = {
            "INFO": "#333",
            "SUCCESS": "#2e7d32",
            "WARN": "#f57c00",
            "ERROR": "#c62828",
        }.get(level, "#333")
        safe = html_escape(message)
        html = f"<span style='color:{color}'>[{ts}] [{level}] {safe}</span>"
        self.log_view.append(html)
        self.log_view.ensureCursorVisible()

    def clear_log(self):
        self.log_view.clear()

    def update_status(self, text: str, color: str = "black"):
        # 使用状态栏显示简短状态
        self.status_bar.showMessage(text)
        # 可选：颜色标签（保留占位）
        _ = color

    def _current_selected_account(self) -> Optional[str]:
        item = self.accounts_list.currentItem()
        if not item:
            return None
        stem = item.data(QtCore.Qt.ItemDataRole.UserRole + 1)
        if stem:
            return str(stem)
        path = item.data(QtCore.Qt.ItemDataRole.UserRole)
        return Path(path).stem if path else item.text()

    def _update_dashboard_data(self, data: dict, account_name: Optional[str] = None):
        # 记录每个账号对应的仪表盘数据
        if account_name:
            self.dashboard_texts[account_name] = data
        current = self._current_selected_account()
        if account_name is None or account_name == current:
            self.dashboard.update_data(data)

    def _show_dashboard_for_selected(self):
        name = self._current_selected_account()
        if not name:
            self.dashboard.clear()
            return
        data = self.dashboard_texts.get(name)
        if data:
            self.dashboard.update_data(data)
        else:
            self.dashboard.clear()

    def _on_account_selection_changed(self, current, _previous):
        self._show_dashboard_for_selected()
        self._sync_refresh_button()
        if not current:
            return
        cookie_path = Path(current.data(QtCore.Qt.ItemDataRole.UserRole))
        self._ensure_dashboard_for_account(cookie_path.stem, cookie_path)

    def _account_is_refreshing(self, account_name: Optional[str]) -> bool:
        if not account_name:
            return False
        return account_name in self._dashboard_fetching or account_name in self._refresh_pending

    def _find_account_item(self, account_name: str) -> Optional[QtWidgets.QListWidgetItem]:
        for i in range(self.accounts_list.count()):
            item = self.accounts_list.item(i)
            if not item:
                continue
            stem = item.data(QtCore.Qt.ItemDataRole.UserRole + 1)
            if stem == account_name:
                return item
        return None

    def _decorate_account_item(
        self,
        item: QtWidgets.QListWidgetItem,
        account_name: str,
        *,
        status: Optional[str] = None,
        meta: Optional[dict] = None,
    ) -> None:
        """按「运行中 / 刷新中 / 需重新登录」独立装饰每个账号条目。"""
        base_label = item.data(QtCore.Qt.ItemDataRole.UserRole + 2)
        if not base_label:
            base_label = account_name
            item.setData(QtCore.Qt.ItemDataRole.UserRole + 2, base_label)

        if status is None:
            status = self.account_status.get(account_name) or "空闲"
        refreshing = self._account_is_refreshing(account_name)
        session_bad = account_name in self._session_invalid

        tip_parts = [str(status)]
        if session_bad:
            tip_parts.append(
                self._session_invalid_reason.get(account_name)
                or "会话已失效，请重新登录该账号"
            )
        if refreshing:
            tip_parts.append("面板刷新中…")
        if meta is None:
            try:
                path = item.data(QtCore.Qt.ItemDataRole.UserRole)
                meta = read_account_meta(Path(path)) if path else {}
            except Exception:
                meta = {}
        key = (meta or {}).get("key")
        if key:
            tip_parts.append(str(key))
        item.setToolTip("\n".join(tip_parts))

        if refreshing:
            item.setText(f"{base_label}  · 刷新中")
            item.setForeground(QtGui.QBrush(QtGui.QColor("#1565c0")))
        elif session_bad:
            item.setText(f"{base_label}  · 需重新登录")
            item.setForeground(QtGui.QBrush(QtGui.QColor("#c62828")))
        else:
            item.setText(str(base_label))
            if "运行中" in str(status):
                item.setForeground(QtGui.QBrush(QtGui.QColor("#2e7d32")))
            else:
                item.setForeground(QtGui.QBrush())

    def _on_account_session_state(self, account_name: str, api_ok: bool, reason: str):
        """更新账号会话有效性：失效则列表标红并提示重新登录。"""
        if not account_name:
            return
        if api_ok:
            self._session_invalid.discard(account_name)
            self._session_invalid_reason.pop(account_name, None)
        else:
            self._session_invalid.add(account_name)
            if reason:
                self._session_invalid_reason[account_name] = reason
        item = self._find_account_item(account_name)
        if item:
            self._decorate_account_item(item, account_name)

    def _on_account_refresh_state(self, account_name: str):
        """某个账号刷新状态变化：只更新该账号条目 + 当前选中账号的按钮文案。"""
        item = self._find_account_item(account_name)
        if item:
            self._decorate_account_item(item, account_name)
        self._sync_refresh_button()
        current = self._current_selected_account()
        if account_name == current:
            if self._account_is_refreshing(account_name):
                self.update_status(f"正在刷新 {account_name}…", "blue")
            elif account_name in self._session_invalid:
                self.update_status(f"{account_name} 会话失效，请重新登录", "red")
            else:
                self.update_status(f"{account_name} 已刷新", "green")

    def _sync_refresh_button(self):
        """按钮状态跟随「当前选中账号」，不因其他账号刷新而被全局锁死。"""
        current = self._current_selected_account()
        busy = self._account_is_refreshing(current)
        self.btn_refresh.setText("刷新中…" if busy else "刷新账号")
        if busy:
            self.btn_refresh.setToolTip(f"{current} 正在拉取面板；可切换到其他账号继续刷新")
        else:
            self.btn_refresh.setToolTip("重新读取账号列表并刷新当前账号面板数据")
        # 始终可点：当前账号刷新中则排队补拉；其他账号互不影响
        self.btn_refresh.setEnabled(True)

    def _ensure_dashboard_for_account(self, account_name: str, cookie_path: Path, *, force: bool = False):
        """选中账号后若还没有面板数据，则后台拉取一次 Rewards 信息。"""
        if not account_name or not cookie_path:
            return
        if not force and account_name in self.dashboard_texts:
            return
        if account_name in self._dashboard_fetching:
            return
        if not cookie_path.exists():
            return
        self._dashboard_fetching.add(account_name)
        self.refresh_state_signal.emit(account_name)
        self.log_signal.emit(f"正在加载账号面板数据: {account_name}", "INFO")
        th = threading.Thread(
            target=self._run_dashboard_fetch_thread,
            args=(account_name, cookie_path),
            daemon=True,
        )
        th.start()

    def _run_dashboard_fetch_thread(self, account_name: str, cookie_path: Path):
        try:
            asyncio.run(self._fetch_dashboard_async(account_name, cookie_path))
        except Exception as e:
            self.log_signal.emit(f"加载面板失败: {e}", "ERROR")
        finally:
            self._dashboard_fetching.discard(account_name)
            # 拉取期间被要求刷新：立刻补一轮（仅该账号）
            need_refetch = account_name in self._dashboard_refetch
            self._dashboard_refetch.discard(account_name)
            if need_refetch:
                # 排队的那一轮必须强制拉取：当前这轮刚写入的面板数据不能挡住它
                self._ensure_dashboard_for_account(account_name, cookie_path, force=True)
                need_refetch = account_name in self._dashboard_fetching
            if not need_refetch:
                self._refresh_pending.discard(account_name)
            self.refresh_state_signal.emit(account_name)

    async def _fetch_dashboard_async(self, account_name: str, cookie_path: Path):
        async with async_playwright() as p:
            browser = await p.chromium.launch(channel=BROWSER_CHANNEL, headless=True)
            try:
                state = load_auth_state(cookie_path)
                context = await browser.new_context(storage_state=state)
                page = await context.new_page()
                await page.goto(
                    "https://rewards.bing.com/dashboard",
                    wait_until=DOMCONTENTLOADED,
                    timeout=60000,
                )
                await page.wait_for_timeout(1200)
                userinfo = await fetch_rewards_userinfo(context, timeout_ms=20000, page=page)
                stats = compute_remaining_searches(userinfo, "windows")
                remaining = stats.get("remaining_searches", 0)
                self._render_dashboard(
                    account_name=account_name,
                    userinfo=userinfo,
                    stats=stats,
                    status_text=f"剩余 {remaining} 次",
                )
                api_ok = userinfo.get("_session_api_ok") if isinstance(userinfo, dict) else None
                warn = (userinfo.get("_auth_warning") if isinstance(userinfo, dict) else None) or ""
                if api_ok is False:
                    self.session_state_signal.emit(account_name, False, str(warn))
                    self.log_signal.emit(
                        f"{account_name} 会话失效：{warn or '请重新登录该账号'}",
                        "WARN",
                    )
                    self.log_signal.emit(f"面板已更新: {account_name}（会话失效）", "WARN")
                else:
                    self.session_state_signal.emit(account_name, True, "")
                    self.log_signal.emit(f"面板已更新: {account_name}", "SUCCESS")
            except Exception as e:
                msg = str(e)
                if "会话已失效" in msg or "重新登录" in msg or "未能解析可用积分" in msg:
                    self.session_state_signal.emit(
                        account_name,
                        False,
                        "Rewards 会话已失效，请重新登录该账号",
                    )
                    self.log_signal.emit(
                        f"{account_name} 会话已失效，请重新登录该账号: {e}",
                        "ERROR",
                    )
                else:
                    self.log_signal.emit(f"无法获取面板数据: {e}", "ERROR")
            finally:
                try:
                    await browser.close()
                except Exception:
                    pass

    def _render_dashboard(self, *, account_name: Optional[str] = None, userinfo=None, stats=None, status_text: str = "", search_index=None, search_total=None):
        """构建并发送结构化仪表盘数据"""
        import time as _time

        prev = self.dashboard_texts.get(account_name) if account_name else None
        
        # 若未能识别 firstName，使用 account_name 作为替代显示
        safe_userinfo = dict(userinfo or {})
        if account_name and not safe_userinfo.get("firstName"):
            safe_userinfo["firstName"] = account_name

        # 无新 userinfo 时保留上一帧，只更新时间/状态，避免任务中途刷空
        if not userinfo and isinstance(prev, dict) and prev:
            data = dict(prev)
            data["time"] = _time.strftime("%H:%M:%S")
            if status_text:
                data["status"] = status_text
            self.dashboard_signal.emit(data, account_name)
            return

        # 构建结构化数据
        data = {
            "time": _time.strftime("%H:%M:%S"),
            "level": "--",
            "total_points": 0,
            "pc_current": 0,
            "pc_max": 0,
            "task_current": 0,
            "task_max": 0,
            "streaks": [],
            "stamps": {},
            "status": status_text or "等待中...",
        }
        
        if safe_userinfo:
            dashboard_info = safe_userinfo.get("dashboard") or safe_userinfo
            user_status = (dashboard_info or {}).get("userStatus") or {}
            level_info = user_status.get("levelInfo") or {}
            data["level"] = (
                level_info.get("activeLevelName")
                or level_info.get("activeLevel")
                or level_info.get("level")
                or "未知"
            )
            data["total_points"] = int(user_status.get("availablePoints") or 0)
        
        # 页面抓取进度（连续打卡/印章）；积分字段可能只在完整 scrape 里才有
        progress = safe_userinfo.get("_progress") if isinstance(safe_userinfo, dict) else None
        has_scrape_points = False
        if isinstance(progress, dict):
            streaks = progress.get("streaks") or []
            if isinstance(streaks, list) and streaks:
                data["streaks"] = streaks
            stamps = progress.get("stamps")
            if isinstance(stamps, dict) and stamps:
                data["stamps"] = stamps
            if "points_current" in progress or "points_max" in progress:
                has_scrape_points = True
                data["pc_current"] = int(progress.get("points_current") or 0)
                data["pc_max"] = int(progress.get("points_max") or 0)
            if "task_current" in progress or "task_max" in progress:
                data["task_current"] = int(progress.get("task_current") or 0)
                data["task_max"] = int(progress.get("task_max") or 0)

        # API 计数器：用于搜索进度；当没有页面「今日积分」时也作为积分展示
        if stats and not has_scrape_points:
            data["pc_current"] = int(stats.get("pc", {}).get("current", 0) or 0)
            data["pc_max"] = int(stats.get("pc", {}).get("max", 0) or 0)
            total_searches = int(stats.get("total_searches", 0) or 0)
            remaining = int(stats.get("remaining_searches", 0) or 0)
            if total_searches > 0 and not data.get("task_max"):
                data["task_current"] = max(0, total_searches - remaining)
                data["task_max"] = total_searches

        # API 刷新常没有连续打卡/印章：沿用上一帧；积分有新 stats 时不回退旧值
        if isinstance(prev, dict):
            if not data.get("streaks") and prev.get("streaks"):
                data["streaks"] = prev.get("streaks") or []
            prev_stamps = prev.get("stamps") if isinstance(prev.get("stamps"), dict) else {}
            cur_stamps = data.get("stamps") if isinstance(data.get("stamps"), dict) else {}
            if prev_stamps and (
                not cur_stamps
                or (cur_stamps.get("current") is None and prev_stamps.get("current") is not None)
            ):
                merged = dict(prev_stamps)
                merged.update({k: v for k, v in cur_stamps.items() if v is not None})
                data["stamps"] = merged
            if data.get("level") in (None, "", "--", "未知") and prev.get("level") not in (None, "", "--"):
                data["level"] = prev.get("level")
            if not data.get("total_points") and prev.get("total_points"):
                data["total_points"] = prev.get("total_points")
            if not has_scrape_points and not stats and not data.get("pc_max") and prev.get("pc_max"):
                data["pc_current"] = prev.get("pc_current", 0)
                data["pc_max"] = prev.get("pc_max", 0)

        self.dashboard_signal.emit(data, account_name)

    async def _periodic_dashboard_refresh(self, context, device_type: str, account_name: Optional[str], task_name: Optional[str], interval: float = 0.1):
        """周期性拉取真实 Rewards 数据并刷新仪表盘，仅影响显示，不改变任务执行速度。

        使用独立 context，避免在任务 context 上开探针页，与每日活动的关页逻辑打架。
        """
        while True:
            if self._should_stop(task_name, account_name):
                break
            probe_ctx = None
            try:
                browser = getattr(context, "browser", None)
                if browser is None or not browser.is_connected():
                    break
                state = await context.storage_state()
                probe_ctx = await browser.new_context(storage_state=state)
                userinfo_live = await fetch_rewards_userinfo(probe_ctx, timeout_ms=20000)
                stats_live = compute_remaining_searches(userinfo_live, device_type)
                remaining_live = stats_live.get("remaining_searches", 0)

                self._render_dashboard(
                    account_name=account_name,
                    userinfo=userinfo_live,
                    stats=stats_live,
                    status_text=f"剩余 {remaining_live} 次",
                    search_index=None,
                    search_total=None,
                )
            except Exception:
                # 网络/抓取失败时忽略，继续下一次
                pass
            finally:
                if probe_ctx is not None:
                    try:
                        await probe_ctx.close()
                    except Exception:
                        pass
            await asyncio.sleep(interval)

    # endregion

    # region 任务控制
    def _warn_if_adb_disconnected(self) -> None:
        if not self.enable_adb_bing_app:
            return
        self._refresh_adb_device_status()
        text = self.lbl_adb_device.text() if hasattr(self, "lbl_adb_device") else ""
        if "已连接" not in text:
            self.log_signal.emit(
                f"已开启应用签到(ADB)，但当前{text or '手机未就绪'}；任务仍会跑网页部分，签到可能失败",
                "WARN",
            )

    def start_task(self):
        item = self.accounts_list.currentItem()
        if not item:
            self.log_signal.emit("请先选择一个账号（cookies 文件）", "WARN")
            return
        cookie_path = Path(item.data(QtCore.Qt.ItemDataRole.UserRole))
        device_type = "windows"
        task_name = f"{cookie_path.stem}_{device_type}"
        
        # 检查该账号是否已在运行
        if task_name in self.running_tasks:
            self.log_signal.emit(f"账号 {cookie_path.stem} 已在运行中", "WARN")
            return

        self._warn_if_adb_disconnected()
        
        self.selected_cookie = cookie_path
        # 重置该账号的停止标记，避免上一次停止后遗留的 True 影响本次启动
        self._reset_stop_flags_for_account(cookie_path.stem)
        self.is_running = True
        # 启动前清除全局停止标志，并更新按钮状态
        self.task_stop_flags.pop("__global", None)
        self._set_buttons_enabled(idle=False)
        self.task_stop_flags[task_name] = False
        self._launch_single(cookie_path, device_type, task_name)
        self.update_status("任务已启动", "green")

    def start_batch_tasks(self):
        files = [Path(self.accounts_list.item(i).data(QtCore.Qt.ItemDataRole.UserRole)) for i in range(self.accounts_list.count())]
        if not files:
            self.log_signal.emit("未找到任何账号 cookies", "WARN")
            return
        self._warn_if_adb_disconnected()
        device_type = "windows"
        self.is_running = True
        self.task_stop_flags.pop("__global", None)
        self._set_buttons_enabled(idle=False)
        for f in files:
            # 批量模式下也先重置账号级停止标记，防止历史 stop 影响
            self._reset_stop_flags_for_account(f.stem)
            task_name = f"{f.stem}_{device_type}"
            self.task_stop_flags[task_name] = False
            self._launch_single(f, device_type, task_name)
        self.update_status("批量任务已启动", "green")

    def stop_task(self):
        # 停止当前选中账号的所有设备任务
        item = self.accounts_list.currentItem()
        if not item:
            self.log_signal.emit("未选择账号", "WARN")
            return
        account = item.text()
        to_stop = [k for k in list(self.running_tasks.keys()) if k.startswith(account + "_")]
        if not to_stop:
            self.log_signal.emit("该账号没有正在运行的任务", "WARN")
            return
        for name in to_stop:
            self.task_stop_flags[name] = True
        self.update_status("停止中...", "red")

    def stop_all_tasks(self):
        if not self.running_tasks:
            self.log_signal.emit("当前无任务在运行", "WARN")
            return
        self.is_running = False
        # 设置全局停止标志，所有循环会检测到
        self.task_stop_flags["__global"] = True
        for name in list(self.running_tasks.keys()):
            self.task_stop_flags[name] = True
        # 更新按钮状态
        self._set_buttons_enabled(idle=False)
        self.update_status("全部停止中...", "red")

    def _launch_single(self, cookie_file: Path, device_type: str, task_name: str):
        th = threading.Thread(target=self._run_task_thread, args=(cookie_file, device_type, task_name), daemon=True)
        th.start()
        self.running_tasks[task_name] = th
        # 启动后按仍在运行的设备集合更新账号状态
        self._recompute_account_status(cookie_file.stem)
        self.refresh_accounts_signal.emit()

    def _run_task_thread(self, cookie_file: Path, device_type: str, task_name: str):
        try:
            asyncio.run(self._execute_single_account(cookie_file, device_type, task_name))
        except Exception as e:
            self.log_signal.emit(f"任务异常: {e}", "ERROR")
        finally:
            # 清理运行标记
            self.running_tasks.pop(task_name, None)
            # 若该账号仍有其他设备在运行，则保持运行中状态
            self._recompute_account_status(cookie_file.stem)
            self.refresh_accounts_signal.emit()
            # 如果没有任何任务在运行，恢复按钮状态
            if not self.running_tasks:
                self.is_running = False
                self._set_buttons_enabled(idle=True)
                self.update_status("已停止或完成", "green")

    async def _execute_single_account(self, cookie_file: Path, device_type: str, task_name: str):
        prefix = f"[{cookie_file.stem}] "
        account_name = cookie_file.stem
        if account_name in self._session_invalid:
            reason = self._session_invalid_reason.get(account_name) or "会话已失效"
            self.log_signal.emit(
                f"{prefix}警告：该账号会话失效（{reason}），任务进度可能记不上，建议先重新登录",
                "WARN",
            )
        ua_value = USER_AGENTS[device_type]
        user_agent = ua_value() if callable(ua_value) else ua_value
        self.log_signal.emit(f"{prefix}启动浏览器，设备: {device_type}", "INFO")
        async with async_playwright() as p:
            launch_kwargs = {"channel": BROWSER_CHANNEL, "headless": self.headless_mode}
            browser = await p.chromium.launch(**launch_kwargs)
            ctx_kwargs = self._context_kwargs(p, device_type, user_agent)
            try:
                ctx_kwargs["storage_state"] = load_auth_state(cookie_file)
            except Exception:
                pass
            context = await browser.new_context(**ctx_kwargs)
            page = await context.new_page()
            
            try:
                await self._run_rewards_search_gui(page, context, device_type, cookie_file.stem, task_name)
                self.log_signal.emit(f"{prefix}任务执行完成！", "SUCCESS")
            except Exception as e:
                self.log_signal.emit(f"{prefix}执行错误: {e}", "ERROR")
            finally:
                try:
                    await browser.close()
                except Exception:
                    pass

    async def _run_rewards_search_gui(
        self,
        page,
        context,
        device_type: str,
        account_name: Optional[str] = None,
        task_name: Optional[str] = None,
    ):
        prefix = f"[{account_name}] " if account_name else ""
        self.log_signal.emit(f"{prefix}正在获取 Rewards 信息...", "INFO")
        try:
            userinfo = await fetch_rewards_userinfo(context, page=page)
            stats = compute_remaining_searches(userinfo, device_type)
            if account_name and isinstance(userinfo, dict):
                api_ok = userinfo.get("_session_api_ok")
                warn = userinfo.get("_auth_warning") or ""
                if api_ok is False:
                    self.session_state_signal.emit(account_name, False, str(warn))
                    self.log_signal.emit(
                        f"{prefix}会话失效：{warn or '请重新登录该账号'}",
                        "WARN",
                    )
                else:
                    # True / None（页面抓取成功）都清掉「需重新登录」
                    self.session_state_signal.emit(account_name, True, "")
        except Exception as e:
            self.log_signal.emit(f"{prefix}无法获取 Rewards 数据: {e}", "WARN")
            if account_name and (
                "会话已失效" in str(e)
                or "重新登录" in str(e)
                or "未能解析可用积分" in str(e)
            ):
                self.session_state_signal.emit(
                    account_name, False, "Rewards 会话已失效，请重新登录该账号"
                )
            userinfo = None
            stats = {
                "remaining_searches": 0,
                "total_searches": 0,
                "device_label": "PC" if device_type == "windows" else "Mobile",
                "max_points": 0,
                "current_points": 0,
                "pc": {"current": 0, "max": 0},
            }

        remaining = stats["remaining_searches"]
        total = stats["total_searches"]
        self.log_signal.emit(f"{prefix}当前设备: {stats['device_label']}", "INFO")
        self.log_signal.emit(f"{prefix}剩余搜索次数: {remaining} / {total}", "INFO")
        # 初次渲染附带剩余次数，避免后续周期刷新覆盖状态前仍然显示空
        self._render_dashboard(
            account_name=account_name,
            userinfo=userinfo,
            stats=stats,
            status_text=f"剩余 {remaining} 次",
            search_index=None,
            search_total=None,
        )
        
        # 周期性刷新（不带 page，避免打断领取/活动）；缺连续打卡字段时由 _render_dashboard 保留上一帧
        refresh_task = asyncio.create_task(
            self._periodic_dashboard_refresh(context, device_type, account_name, task_name, interval=5.0)
        )

        def _should_stop() -> bool:
            return self._should_stop(task_name, account_name)

        def _task_log(msg: str) -> None:
            self.log_signal.emit(f"{prefix}{msg}", "INFO")

        # 1) 自动领取（活动前）
        if self.enable_auto_claim and not _should_stop():
            try:
                await claim_available_rewards(
                    page, context=context, log=_task_log, should_stop=_should_stop
                )
            except Exception as e:
                self.log_signal.emit(f"{prefix}自动领取失败: {e}", "WARN")

        # 2) 每日活动
        if self.enable_daily_activities and not _should_stop():
            try:
                page, _ = await complete_daily_activities(
                    page,
                    context,
                    log=_task_log,
                    should_stop=_should_stop,
                )
            except Exception as e:
                self.log_signal.emit(f"{prefix}每日活动失败: {e}", "WARN")
                try:
                    browser = getattr(context, "browser", None)
                    if browser is None or not browser.is_connected():
                        self.log_signal.emit(
                            f"{prefix}浏览器已关闭，跳过后续搜索/领取",
                            "WARN",
                        )
                        try:
                            refresh_task.cancel()
                        except Exception:
                            pass
                        return
                    pages = [
                        p
                        for p in context.pages
                        if not p.is_closed() and not is_rewards_probe_page(p)
                    ]
                    if pages:
                        page = pages[-1]
                    else:
                        page = await context.new_page()
                except Exception as recover_err:
                    self.log_signal.emit(
                        f"{prefix}页面恢复失败，跳过后续步骤: {recover_err}",
                        "WARN",
                    )
                    try:
                        refresh_task.cancel()
                    except Exception:
                        pass
                    return

        # 2.5) 真机必应「应用」签到：先切到当前 cookie 对应已保存账号，再点签入
        if self.enable_adb_bing_app and not _should_stop():
            try:
                await complete_bing_app_checkin(
                    account_email=account_name,
                    log=_task_log,
                    should_stop=_should_stop,
                )
            except Exception as e:
                self.log_signal.emit(f"{prefix}ADB 应用签到失败: {e}", "WARN")

        # 3) 搜索任务（若仍有剩余）
        need_search = total > 0 and remaining > 0 and stats.get("max_points", 0) > 0
        if not need_search:
            self.log_signal.emit(f"{prefix}搜索任务已完成或无需执行，跳过搜索", "INFO")
            self._render_dashboard(
                account_name=account_name,
                userinfo=userinfo,
                stats=stats,
                status_text="剩余 0 次",
                search_index=None,
                search_total=None,
            )
        else:
            delay_cfg = SEARCH_CONFIG["pc"] if device_type == "windows" else SEARCH_CONFIG["mobile"]
            min_ms = delay_cfg["min_delay_ms"]
            max_ms = delay_cfg["max_delay_ms"]

            if not _is_bing_search_page(page.url or ""):
                try:
                    await page.goto("https://www.bing.com", wait_until="commit", timeout=25000)
                except Exception:
                    pass
            await asyncio.sleep(2)

            # 使用实时剩余次数动态计算循环次数，避免因初始估计误差导致提前结束
            current_remaining = remaining
            executed = 0
            # 保险上限，防止意外无限循环（通常 total 就是每天的最大搜索次数）
            safety_cap = max(total, remaining, 30) * 3

            while current_remaining > 0 and executed < safety_cap:
                if self._should_stop(task_name, account_name):
                    self.log_signal.emit(f"{prefix}任务已停止", "WARN")
                    self._render_dashboard(
                        account_name=account_name,
                        userinfo=userinfo,
                        stats=stats,
                        status_text=f"已停止，剩余 {current_remaining} 次",
                        search_index=None,
                        search_total=None,
                    )
                    break

                executed += 1
                query = generate_random_query()
                try:
                    self.log_signal.emit(f"{prefix}搜索: {query} | 剩余 {current_remaining} 次", "INFO")
                    self.status_signal.emit(f"搜索中，剩余 {current_remaining} 次", "orange")

                    ok = False
                    try:
                        ok = await asyncio.wait_for(_perform_bing_search_like_human(page, query), timeout=75)
                    except asyncio.TimeoutError:
                        self.log_signal.emit(f"{prefix}搜索超时，重试...", "WARN")
                        try:
                            await page.goto("https://www.bing.com", wait_until="commit", timeout=20000)
                        except Exception:
                            pass
                        ok = False
                    except Exception:
                        ok = False

                    if not ok:
                        if not await _goto_bing_search(page, query):
                            self.log_signal.emit(f"{prefix}搜索页未能加载，稍后重试", "WARN")
                    await _maybe_human_scroll(page)
                    await _maybe_click_one_result(page)

                except Exception as e:
                    self.log_signal.emit(f"{prefix}搜索失败: {e}", "WARN")
                    try:
                        await page.goto("https://www.bing.com", wait_until="commit", timeout=20000)
                    except Exception:
                        pass

                # 执行完一次搜索后更新剩余次数：
                # 1) 先本地 -1，避免面板抓取一直返回同一错误值导致无限搜
                # 2) 实时刷新只允许「下降」或「清零」，禁止把剩余次数又抬回去
                current_remaining = max(0, current_remaining - 1)
                try:
                    userinfo_live = await fetch_rewards_userinfo(context, page=page)
                    stats_live = compute_remaining_searches(userinfo_live, device_type)
                    live_remaining = int(stats_live.get("remaining_searches") or 0)
                    total = stats_live.get("total_searches", total)
                    userinfo = userinfo_live
                    stats = stats_live
                    if live_remaining < current_remaining:
                        current_remaining = live_remaining
                    safety_cap = max(safety_cap, max(total, current_remaining, 30) * 3)
                    self._render_dashboard(
                        account_name=account_name,
                        userinfo=userinfo_live,
                        stats=stats_live,
                        status_text=f"剩余 {current_remaining} 次",
                        search_index=None,
                        search_total=None,
                    )
                except Exception:
                    self._render_dashboard(
                        account_name=account_name,
                        userinfo=userinfo,
                        stats=stats,
                        status_text=f"剩余 {current_remaining} 次",
                        search_index=None,
                        search_total=None,
                    )

                if current_remaining <= 0:
                    self.log_signal.emit(f"{prefix}剩余搜索已清零，任务完成。", "SUCCESS")
                    break

                delay_ms = random.randint(min_ms, max_ms)
                delay_sec = delay_ms / 1000
                self.log_signal.emit(f"{prefix}等待 {delay_sec:.1f} 秒...", "INFO")
                step = 0.5
                slept = 0.0
                while slept < delay_sec:
                    await asyncio.sleep(step)
                    slept += step
                    if self._should_stop(task_name, account_name):
                        break
                if self._should_stop(task_name, account_name):
                    self.log_signal.emit(f"{prefix}任务已停止", "WARN")
                    self._render_dashboard(
                        account_name=account_name,
                        userinfo=userinfo,
                        stats=stats,
                        status_text=f"已停止，剩余 {current_remaining} 次",
                        search_index=None,
                        search_total=None,
                    )
                    break

        # 4) 活动/搜索后再领取一次（积分入账有延迟，稍后再补一次）
        if self.enable_auto_claim and not _should_stop():
            try:
                await claim_available_rewards(
                    page, context=context, log=_task_log, should_stop=_should_stop
                )
                if not _should_stop():
                    await asyncio.sleep(8)
                    await claim_available_rewards(
                        page, context=context, log=_task_log, should_stop=_should_stop
                    )
            except Exception as e:
                self.log_signal.emit(f"{prefix}结束领取失败: {e}", "WARN")

        # 结束前停止周期刷新任务
        try:
            refresh_task.cancel()
        except Exception:
            pass

        try:
            userinfo2 = await fetch_rewards_userinfo(context, page=page)
            stats2 = compute_remaining_searches(userinfo2, device_type)
            self.log_signal.emit(f"{prefix}最新进度: {stats2['current_points']} / {stats2['max_points']}", "INFO")
            self._render_dashboard(
                account_name=account_name,
                userinfo=userinfo2,
                stats=stats2,
                status_text=f"剩余 {stats2.get('remaining_searches', 0)} 次",
                search_index=None,
                search_total=None,
            )
        except Exception as e:
            self.log_signal.emit(f"{prefix}刷新最新进度失败: {e}", "WARN")

    def _should_stop(self, task_name: Optional[str], account_name: Optional[str]) -> bool:
        if task_name and self.task_stop_flags.get(task_name):
            return True
        if account_name and self.task_stop_flags.get(f"{account_name}_windows"):
            return True
        if self.task_stop_flags.get("__global"):
            return True
        return False

    def _reset_stop_flags_for_account(self, account_name: str):
        """启动任务前重置该账号的停止标记，避免上次停止后直接终止本次任务。"""
        key = f"{account_name}_windows"
        if key in self.task_stop_flags and self.task_stop_flags[key]:
            self.task_stop_flags[key] = False

    @staticmethod
    def _context_kwargs(p, device_type: str, user_agent: str):
        return {
            "user_agent": user_agent,
            "viewport": {"width": 1920, "height": 1080},
            "screen": {"width": 1920, "height": 1080},
            "locale": "zh-CN",
            # 与旧版体验一致，设置系统时区
            "timezone_id": "Asia/Shanghai",
        }

    # 事件响应
    def _on_headless_changed(self, _checked: bool):
        self.headless_mode = self.cb_headless.isChecked()
        self.save_config()

    def _on_task_options_changed(self, _checked: bool):
        self.enable_daily_activities = self.cb_daily.isChecked()
        self.enable_auto_claim = self.cb_claim.isChecked()
        self.enable_adb_bing_app = self.cb_adb_app.isChecked()
        self.save_config()
        self._refresh_adb_device_status()

    def _refresh_adb_device_status(self) -> None:
        """顶部显示 ADB 手机连接状态。"""
        if not hasattr(self, "lbl_adb_device"):
            return
        if not self.cb_adb_app.isChecked():
            self.lbl_adb_device.setText("手机: 已关闭")
            self.lbl_adb_device.setStyleSheet("color: #888;")
            return
        try:
            adb = resolve_adb_path()
            if not adb:
                self.lbl_adb_device.setText("手机: 无 adb")
                self.lbl_adb_device.setStyleSheet("color: #c0392b;")
                self.lbl_adb_device.setToolTip("未找到 adb（请保留 Assets/platform-tools）")
                return
            devices = list_devices(adb)
            ready = [d for d in devices if d.get("state") == "device"]
            unauthorized = [d for d in devices if d.get("state") == "unauthorized"]
            offline = [d for d in devices if d.get("state") not in ("device", "unauthorized")]
            if ready:
                d0 = ready[0]
                model = d0.get("model") or d0.get("device") or ""
                serial = d0.get("serial") or ""
                label = model or serial
                extra = f" 等{len(ready)}台" if len(ready) > 1 else ""
                self.lbl_adb_device.setText(f"手机: 已连接 {label}{extra}")
                self.lbl_adb_device.setStyleSheet("color: #27ae60;")
                tip = "\n".join(
                    f"{d.get('serial')} ({d.get('model') or d.get('state')})" for d in ready
                )
                self.lbl_adb_device.setToolTip(tip or serial)
            elif unauthorized:
                self.lbl_adb_device.setText("手机: 待授权")
                self.lbl_adb_device.setStyleSheet("color: #d35400;")
                self.lbl_adb_device.setToolTip("请在手机上允许 USB 调试授权")
            elif offline:
                self.lbl_adb_device.setText("手机: 离线/未就绪")
                self.lbl_adb_device.setStyleSheet("color: #d35400;")
                self.lbl_adb_device.setToolTip(
                    "\n".join(f"{d.get('serial')}: {d.get('state')}" for d in offline)
                )
            else:
                self.lbl_adb_device.setText("手机: 未连接")
                self.lbl_adb_device.setStyleSheet("color: #c0392b;")
                self.lbl_adb_device.setToolTip("请用 USB 连接手机并开启 USB 调试")
        except Exception as e:
            self.lbl_adb_device.setText("手机: 检测失败")
            self.lbl_adb_device.setStyleSheet("color: #c0392b;")
            self.lbl_adb_device.setToolTip(str(e)[:200])

    # Qt 生命周期
    def closeEvent(self, event: QtGui.QCloseEvent):  # noqa: N802
        if self.is_running:
            res = QtWidgets.QMessageBox.question(
                self,
                "退出",
                "任务正在运行，确定要退出吗？",
                QtWidgets.QMessageBox.StandardButton.Ok,
                QtWidgets.QMessageBox.StandardButton.Cancel,
            )
            if res != QtWidgets.QMessageBox.StandardButton.Ok:
                event.ignore()
                return
            self.stop_all_tasks()
        event.accept()

    # 统一控制按钮状态，贴近旧版 GUI 的交互逻辑
    def _set_buttons_enabled(self, *, idle: bool):
        # idle=True 表示没有任务在运行
        self._sync_refresh_button()  # 刷新按钮按「当前账号」独立状态，不因其他账号锁死
        self.btn_add_account.setEnabled(True)  # 添加账号始终可用（运行时也可添加）
        self.btn_delete_account.setEnabled(idle)  # 删除账号仅空闲时可用
        self.btn_start.setEnabled(True)  # 开始按钮始终可用（可运行其他账号）
        self.btn_batch.setEnabled(idle)  # 批量开始仅空闲时可用
        # 停止按钮仅在非 idle 时可用
        self.btn_stop.setEnabled(not idle)
        self.btn_stop_all.setEnabled(not idle)

    def _recompute_account_status(self, account_name: str) -> None:
        """根据当前运行线程，更新指定账号的状态文本。"""
        running_devs = [
            name.split("_", 1)[1]
            for name in list(self.running_tasks.keys())
            if name.startswith(account_name + "_")
        ]
        order = {"windows": 0, "iphone": 1}
        running_devs = list(dict.fromkeys(running_devs))
        running_devs.sort(key=lambda d: order.get(d, 99))
        self.account_status[account_name] = f"运行中: {', '.join(running_devs)}" if running_devs else "空闲"


def main():
    app = QtWidgets.QApplication(sys.argv)
    # 设置应用级图标，确保标题栏与任务栏图标一致
    try:
        icon_candidates = [
            _get_exe_dir() / "Assets" / "ico.png",
            _get_bundle_dir() / "Assets" / "ico.png",
        ]
        for icon_path in icon_candidates:
            if icon_path.exists():
                app.setWindowIcon(QtGui.QIcon(str(icon_path)))
                break
    except Exception:
        pass
    window = RewardsGUI()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()


