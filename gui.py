from __future__ import annotations

import asyncio
import json
import random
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
    refresh_state_signal = QtCore.pyqtSignal(bool)     # (是否刷新中)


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
        # 手动刷新尚未出结果的账号，用于「刷新中…」状态
        self._refresh_pending: set[str] = set()
        self._refresh_busy: bool = False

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
        self.btn_refresh.setToolTip("重新读取账号列表并刷新面板数据")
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
        self.refresh_state_signal.connect(self._set_refresh_busy)
        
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
        return bool(names & self._AUTH_COOKIE_NAMES)

    async def _userinfo_indicates_login(self, context, page=None) -> bool:
        try:
            userinfo = await fetch_rewards_userinfo(context, timeout_ms=8000, page=page)
            dashboard = userinfo.get("dashboard") or userinfo
            user_status = (dashboard or {}).get("userStatus") or {}
            return (
                user_status.get("availablePoints") is not None
                or bool(user_status.get("isRewardsUser"))
                or bool(userinfo.get("isRewardsUser"))
                or bool(user_status.get("ePuid"))
            )
        except Exception:
            return False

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
                    return True
            except Exception:
                continue

        try:
            text = await page.evaluate("() => (document.body && document.body.innerText) || ''")
            text = text or ""
            if any(k in text for k in ("可用积分", "Available points", "点数", "Rewards")) and (
                "登录" not in text[:80]
            ):
                # 粗略判断：页面正文已出现积分相关文案
                if any(k in text for k in ("可用积分", "Available points", "每日任务", "Daily set")):
                    return True
        except Exception:
            pass
        return False

    async def _is_rewards_logged_in(self, page, context) -> bool:
        """综合 URL / DOM / Cookie / API 判断是否已登录。"""
        if await self._userinfo_indicates_login(context):
            return True
        if await self._page_looks_logged_in(page):
            return True
        return False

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
                    "请在弹出的 Chrome 中完成登录；进入 Rewards 主页后会直接保存当前 Cookie",
                    "INFO",
                )

                deadline = time.time() + 1800  # 30 分钟
                logged_in = False
                stable_since = None
                last_status_log = 0.0
                navigated_after_auth = False
                last_api_probe = 0.0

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

                    # 已有登录 Cookie 但还停在登录域/非 Rewards 时，主动拉回 Rewards
                    if (
                        not navigated_after_auth
                        and await self._has_auth_cookies(context)
                        and (self._is_login_host(status_url) or "rewards.bing.com" not in status_url)
                    ):
                        try:
                            self.log_signal.emit("检测到登录 Cookie，正在跳转到 Rewards...", "INFO")
                            await current.goto(
                                "https://rewards.bing.com/",
                                wait_until=DOMCONTENTLOADED,
                                timeout=60000,
                            )
                            navigated_after_auth = True
                            stable_since = None
                        except Exception as e:
                            self.log_signal.emit(f"跳转 Rewards 失败: {e}", "WARN")

                    ok = False
                    # 1) 页面内 API（真实 Cookie）成功
                    if now - last_api_probe >= 4:
                        last_api_probe = now
                        for pg in pages:
                            if self._is_rewards_home_url(getattr(pg, "url", "") or ""):
                                if await self._userinfo_indicates_login(context, page=pg):
                                    current = pg
                                    ok = True
                                    break
                            if await self._page_looks_logged_in(pg):
                                current = pg

                    # 2) 已稳定停留在 Rewards 主页：直接采用当前浏览器 Cookie（按你的要求）
                    on_rewards = any(self._is_rewards_home_url(u) for u in urls)
                    if on_rewards:
                        if stable_since is None:
                            stable_since = now
                            self.log_signal.emit("已进入 Rewards 页面，确认停留后保存 Cookie...", "INFO")
                        elif now - stable_since >= 5:
                            ok = True
                    else:
                        stable_since = None

                    if ok:
                        page = current
                        logged_in = True
                        break

                    await asyncio.sleep(1.0)

                if not logged_in:
                    self.log_signal.emit("登录超时或已取消", "WARN")
                    return

                self.log_signal.emit("正在保存当前浏览器登录 Cookie...", "INFO")
                # 保存前先进入 dashboard，确保会话落在可用页面
                try:
                    await page.goto(
                        "https://rewards.bing.com/dashboard",
                        wait_until=DOMCONTENTLOADED,
                        timeout=60000,
                    )
                    await page.wait_for_timeout(1500)
                except Exception:
                    pass

                account = await resolve_account_identity(page, context)
                cookie_file, removed = await save_account_session(context, cookies_dir, account)
                account_name = cookie_file.stem
                self.log_signal.emit(f"会话已保存: {account_name}", "SUCCESS")
                if removed:
                    names = ", ".join(p.stem for p in removed)
                    self.log_signal.emit(f"已合并同账号重复项: {names}", "INFO")
                self._prefer_account_on_refresh = account_name

                # 面板数据尽量刷新；失败也不回滚已保存的 Cookie
                try:
                    userinfo_ok = await fetch_rewards_userinfo(context, timeout_ms=20000, page=page)
                    stats = compute_remaining_searches(userinfo_ok, "windows")
                    remaining = stats.get("remaining_searches", 0)
                    self._render_dashboard(
                        account_name=account_name,
                        userinfo=userinfo_ok,
                        stats=stats,
                        status_text=f"剩余 {remaining} 次",
                    )
                    src = userinfo_ok.get("_source") if isinstance(userinfo_ok, dict) else None
                    suffix = "（页面抓取）" if src == "page_scrape" else ""
                    self.log_signal.emit(f"已刷新账号面板: {account_name}{suffix}", "SUCCESS")
                except Exception as e:
                    self.log_signal.emit(f"Cookie 已保存，但面板刷新失败: {e}", "WARN")
                    # 留给后续选中账号时的后台加载再试一次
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
        # 仅在手动刷新时清空面板缓存；任务启停触发的列表刷新要保留仪表盘，避免点「开始」后数据闪空
        if reload_dashboard and prev:
            self.dashboard_texts.pop(prev, None)
            # 正在拉取时不要清掉「拉取中」标记：否则连点刷新会并发开多个浏览器拉同一账号。
            # 改为排队，等当前这轮结束再补拉一次。
            if prev in self._dashboard_fetching:
                self._dashboard_refetch.add(prev)
            self._refresh_pending.add(prev)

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

        self.accounts_list.clear()
        try:
            # 与原始逻辑保持一致：内部自动从可写目录/资源目录查找
            files = get_cookie_files()
        except Exception:
            files = sorted(self.cookies_dir.glob("*.json"))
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
            # 状态文本
            tip = status
            key = meta.get("key")
            if key:
                tip = f"{status}\n{key}"
            if tip:
                item.setToolTip(str(tip))
                # 运行中使用轻微绿色高亮
                if "运行中" in status:
                    item.setForeground(QtGui.QBrush(QtGui.QColor("#2e7d32")))
            self.accounts_list.addItem(item)
            if prev and (f.stem == prev or label == prev):
                selected_row = idx

        if self.accounts_list.count() > 0:
            self.accounts_list.setCurrentRow(selected_row)
            item = self.accounts_list.currentItem()
            if item:
                cookie_path = Path(item.data(QtCore.Qt.ItemDataRole.UserRole))
                self._ensure_dashboard_for_account(cookie_path.stem, cookie_path)

        # 手动刷新但没真正进入拉取（如 cookie 缺失）：别一直停在「刷新中」
        if reload_dashboard and prev:
            if prev not in self._dashboard_fetching:
                self._refresh_pending.discard(prev)
                self._dashboard_refetch.discard(prev)
            self._update_refresh_busy()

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
        if not current:
            return
        cookie_path = Path(current.data(QtCore.Qt.ItemDataRole.UserRole))
        self._ensure_dashboard_for_account(cookie_path.stem, cookie_path)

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
            # 拉取期间被要求刷新：立刻补一轮，期间保持「刷新中」
            need_refetch = account_name in self._dashboard_refetch
            self._dashboard_refetch.discard(account_name)
            if need_refetch:
                # 排队的那一轮必须强制拉取：当前这轮刚写入的面板数据不能挡住它
                self._ensure_dashboard_for_account(account_name, cookie_path, force=True)
                need_refetch = account_name in self._dashboard_fetching
            if not need_refetch:
                self._refresh_pending.discard(account_name)
            self.refresh_state_signal.emit(bool(self._refresh_pending))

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
                src = userinfo.get("_source") if isinstance(userinfo, dict) else None
                suffix = "（页面抓取）" if src == "page_scrape" else ""
                self.log_signal.emit(f"面板已更新: {account_name}{suffix}", "SUCCESS")
            except Exception as e:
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
        """周期性拉取真实 Rewards 数据并刷新仪表盘，仅影响显示，不改变任务执行速度。"""
        while True:
            if self._should_stop(task_name, account_name):
                break
            try:
                userinfo_live = await fetch_rewards_userinfo(context)
                stats_live = compute_remaining_searches(userinfo_live, device_type)
                remaining_live = stats_live.get("remaining_searches", 0)
                total_live = stats_live.get("total_searches", 0)

                self._render_dashboard(
                    account_name=account_name,
                    userinfo=userinfo_live,
                    stats=stats_live,
                    status_text=f"剩余 {remaining_live} 次",
                    search_index=None,
                    search_total=None,
                )
            except Exception:
                # 网络/接口失败时忽略，继续下一次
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
        except Exception as e:
            self.log_signal.emit(f"{prefix}无法获取 Rewards 数据: {e}", "WARN")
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
                    pages = [p for p in context.pages if not p.is_closed()]
                    if pages:
                        page = pages[-1]
                except Exception:
                    pass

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

                # 执行完一次搜索后，实时获取最新剩余次数
                try:
                    userinfo_live = await fetch_rewards_userinfo(context, page=page)
                    stats_live = compute_remaining_searches(userinfo_live, device_type)
                    current_remaining = stats_live.get("remaining_searches", current_remaining)
                    total = stats_live.get("total_searches", total)
                    userinfo = userinfo_live
                    stats = stats_live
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
                    current_remaining = max(0, current_remaining - 1)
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
        self.btn_refresh.setEnabled(not self._refresh_busy)  # 刷新中禁用，避免并发重复刷新
        self.btn_add_account.setEnabled(True)  # 添加账号始终可用（运行时也可添加）
        self.btn_delete_account.setEnabled(idle)  # 删除账号仅空闲时可用
        self.btn_start.setEnabled(True)  # 开始按钮始终可用（可运行其他账号）
        self.btn_batch.setEnabled(idle)  # 批量开始仅空闲时可用
        # 停止按钮仅在非 idle 时可用
        self.btn_stop.setEnabled(not idle)
        self.btn_stop_all.setEnabled(not idle)

    def _set_refresh_busy(self, busy: bool):
        """刷新进行中：按钮改文案并禁用，给出明确状态反馈。"""
        was_busy = self._refresh_busy
        self._refresh_busy = bool(busy)
        self.btn_refresh.setText("刷新中…" if self._refresh_busy else "刷新账号")
        self.btn_refresh.setToolTip(
            "正在拉取账号面板数据…" if self._refresh_busy else "重新读取账号列表并刷新面板数据"
        )
        self.btn_refresh.setEnabled(not self._refresh_busy)
        if self._refresh_busy and not was_busy:
            self.update_status("正在刷新账号…", "blue")
        elif was_busy and not self._refresh_busy:
            self.update_status("账号已刷新", "green")

    def _update_refresh_busy(self):
        self._set_refresh_busy(bool(self._refresh_pending))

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


