import asyncio
import json
import os
import random
import re
import sys
import time
import weakref
from pathlib import Path
from typing import Optional
from urllib.parse import quote_plus, urlparse

from playwright.async_api import async_playwright

# 常量：集中管理字符串，避免拼写检查对字符串字面量误报
BROWSER_CHANNEL = "msedge"
DOMCONTENTLOADED = "domcontentloaded"

# 记录程序启动时间，用于展示运行时长
APP_START_TS = time.time()


async def _maybe_click(page, selectors: list[str]) -> bool:
    """尝试点击一组 selector 中第一个可点击的元素。"""
    for sel in selectors:
        try:
            el = await page.query_selector(sel)
            if not el:
                continue
            try:
                if not await el.is_visible():
                    continue
            except Exception:
                # 部分情况下 is_visible 可能抛异常（比如 detached）
                pass
            await el.click(timeout=1500)
            return True
        except Exception:
            continue
    return False


async def _maybe_accept_bing_dialogs(page) -> None:
    """尽量处理 Bing/Consent 弹窗（失败也不影响主流程）。"""
    # 常见的 consent/隐私提示按钮（不同地区/语言可能不同）
    selectors = [
        "#bnp_btn_accept",  # Bing Cookie banner
        "button#bnp_btn_accept",
        "button:has-text('Accept')",
        "button:has-text('I agree')",
        "button:has-text('同意')",
        "button:has-text('接受')",
        "button:has-text('我同意')",
    ]
    try:
        await _maybe_click(page, selectors)
    except Exception:
        pass


async def _human_type_into_search_box(page, query: str) -> None:
    """更像真人：点击搜索框 -> 全选清空 -> 逐字输入。"""
    box = "#sb_form_q"
    await page.wait_for_selector(box, state="visible", timeout=8000)
    await page.click(box)
    # 全选清空（在 Windows/Linux 下 Control+A 更通用）
    try:
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Backspace")
    except Exception:
        # 兜底：直接填充
        pass

    # 逐字输入：Playwright 的 delay 是“每个字符”的延时（毫秒）
    per_char_delay = random.randint(55, 140)
    await page.keyboard.type(query, delay=per_char_delay)

    # 给联想/脚本一点反应时间
    await asyncio.sleep(random.uniform(0.2, 0.9))


async def _maybe_human_scroll(page) -> None:
    """轻量随机滚动，避免过于“机械”。"""
    # 保守：不是每次都滚
    if random.random() > 0.65:
        return
    try:
        dy = random.randint(250, 1200)
        await page.mouse.wheel(0, dy)
        await asyncio.sleep(random.uniform(0.4, 1.4))
        # 少量概率再滚回一点
        if random.random() < 0.25:
            await page.mouse.wheel(0, -random.randint(120, 500))
            await asyncio.sleep(random.uniform(0.2, 0.8))
    except Exception:
        return


async def _maybe_click_one_result(page) -> None:
    """偶尔点开一个自然结果再返回（默认很保守）。"""
    # 风险控制：点击结果更接近真人，但也更容易引入不可控跳转
    if random.random() > 0.15:
        return
    try:
        links = await page.query_selector_all("li.b_algo h2 a")
        if not links:
            return
        # 选前 1~3 条更像随手点
        candidates = links[: min(len(links), 3)]
        link = random.choice(candidates)
        try:
            await link.scroll_into_view_if_needed()
        except Exception:
            pass
        await asyncio.sleep(random.uniform(0.2, 0.8))

        await link.click(timeout=3000)
        await page.wait_for_load_state(DOMCONTENTLOADED, timeout=15000)
        await asyncio.sleep(random.uniform(2.0, 6.0))
        try:
            await page.go_back(wait_until=DOMCONTENTLOADED, timeout=15000)
        except Exception:
            # go_back 不行就不强求
            pass
    except Exception:
        return


_BING_HOSTS = {"www.bing.com", "cn.bing.com", "bing.com"}


def _is_bing_search_page(url: str) -> bool:
    """判断当前是否停在可搜索的 Bing 主页/结果页。

    注意不能用 `"bing.com" in url`：rewards.bing.com 也包含该子串，
    会把 Rewards 页面误判成 Bing 页，导致找不到搜索框。
    """
    try:
        host = (urlparse(url or "").netloc or "").lower()
    except Exception:
        return False
    return host in _BING_HOSTS


async def _wait_bing_search_ready(page, *, timeout_ms: int = 12000) -> bool:
    """等 Bing 页可用：搜索框已出现，或结果列表已渲染。"""
    try:
        await page.wait_for_selector(
            "#sb_form_q, li.b_algo, #b_results", state="attached", timeout=timeout_ms
        )
        return True
    except Exception:
        return False


async def _wait_bing_results(page, *, timeout_ms: int = 20000) -> bool:
    """等 Enter 提交后真正落到搜索结果页：URL 变了、且结果容器出现。

    只等 `#sb_form_q` 是不够的——提交前首页就有这个搜索框，
    会立刻命中从而把“还没搜成”误判成成功。
    """
    deadline = time.monotonic() + max(3.0, timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        try:
            url = page.url or ""
        except Exception:
            url = ""
        if _is_bing_search_page(url) and "/search" in url:
            try:
                await page.wait_for_selector(
                    "li.b_algo, #b_results", state="attached", timeout=4000
                )
                return True
            except Exception:
                pass
        await page.wait_for_timeout(400)
    return False


async def _ensure_bing_search_ready(page) -> bool:
    """确保停在可搜索的 Bing 页；Rewards/其他站点的页面会先跳回首页。"""
    if _is_bing_search_page(page.url or "") and await _wait_bing_search_ready(
        page, timeout_ms=2500
    ):
        return True
    try:
        await page.goto("https://www.bing.com", wait_until="commit", timeout=12000)
    except Exception:
        pass
    if await _wait_bing_search_ready(page, timeout_ms=8000):
        return True
    # 首屏没起来（骨架/错误页），给一次重新加载的机会
    try:
        await page.reload(wait_until="commit", timeout=12000)
    except Exception:
        return False
    return await _wait_bing_search_ready(page, timeout_ms=8000)


async def _goto_bing_search(page, query: str, *, timeout_ms: int = 20000) -> bool:
    """打开搜索页，对“导航超时但页面其实已跳过去”的情况保持容忍。"""
    search_url = f"https://www.bing.com/search?q={quote_plus(query)}"
    try:
        # commit：不等待资源加载完成，避免 Bing 重定向（cn.bing.com）时干等 domcontentloaded
        await page.goto(search_url, wait_until="commit", timeout=timeout_ms)
    except Exception:
        # 超时也可能已经跳过去了，交给下面的结果判断
        pass
    try:
        await page.wait_for_load_state(DOMCONTENTLOADED, timeout=12000)
    except Exception:
        pass
    return await _wait_bing_results(page, timeout_ms=12000)


async def _perform_bing_search_like_human(page, query: str) -> bool:
    """对齐 userscript：在搜索框输入并提交，而不是每次直接跳转 search?q=。"""
    try:
        # 上一步的面板刷新可能把页面带到 rewards.bing.com/earn，需要先回 Bing 首页
        if not await _ensure_bing_search_ready(page):
            return False

        await _maybe_accept_bing_dialogs(page)
        await _human_type_into_search_box(page, query)

        # userscript 本质上是 form submit / click go；这里用 Enter 提交
        await page.keyboard.press("Enter")
        return await _wait_bing_results(page, timeout_ms=20000)
    except Exception:
        return False


def _get_exe_dir() -> Path:

    try:
        return Path(sys.argv[0]).resolve().parent
    except Exception:
        return Path.cwd()


def _get_bundle_dir() -> Path:
    """返回运行时资源目录。

    - 源码运行：等同于 main.py 所在目录
    - Nuitka onefile：等同于临时解压目录（__file__ 所在）
    """
    try:
        return Path(__file__).resolve().parent
    except Exception:
        return _get_exe_dir()


def _sanitize_filename(name: str) -> str:
    """把账号名转为 Windows 可用的文件名。"""
    # Windows 禁止字符: < > : " / \ | ? *
    invalid = '<>:"/\\|?*'
    cleaned = "".join("_" if ch in invalid else ch for ch in (name or ""))
    cleaned = cleaned.strip().strip(".")
    return cleaned or "未知账户"


# 定义User-Agent
USER_AGENTS = {
    "windows": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0",
}

DASHBOARD_REFRESH_SECONDS = 30

SEARCH_CONFIG = {
    "points_per_search": 3,
    # PC 模式的随机等待区间（毫秒）
    "pc": {"min_delay_ms": 50_000, "max_delay_ms": 100_000},
}

SEARCH_KEYWORDS = [
    # 通用/信息
    "weather", "local weather", "today forecast", "news", "breaking news", "world news", "business news",
    "sports", "score", "highlights", "finance", "stock", "market news", "exchange rate", "inflation",
    "movies", "movie reviews", "box office", "tv series", "streaming", "anime", "documentary",
    "tech", "technology trends", "gadgets", "smartphone", "laptop", "windows tips", "edge browser",
    "food", "recipe", "easy dinner", "coffee", "tea", "baking", "dessert", "travel", "hotel", "flight",
    "music", "playlist", "podcast", "art", "museum", "photography", "design", "architecture",

    # 学习/知识
    "history", "world history", "ancient civilizations", "science", "biology", "chemistry", "physics",
    "math", "algebra", "geometry", "calculus", "statistics", "psychology", "philosophy", "economics",
    "nature", "wildlife", "plants", "space", "astronomy", "planets", "nasa", "space telescope",
    "geography", "maps", "time zone", "languages", "english learning", "grammar", "vocabulary",

    # 生活方式/健康
    "health", "fitness", "workout", "running", "yoga", "sleep", "nutrition", "meditation",
    "mental health", "stress relief", "habits", "productivity", "time management",

    # 运动/赛事
    "football", "soccer", "basketball", "tennis", "baseball", "formula 1", "olympics", "world cup",
    "nba", "nfl", "mlb", "uefa", "premier league", "champions league",

    # 汽车/交通
    "cars", "car review", "electric car", "tesla", "ev charging", "hybrid car", "motorcycle",
    "public transport", "traffic", "driving tips",

    # 游戏/娱乐
    "games", "video games", "pc gaming", "console", "esports", "game guide", "walkthrough",
    "minecraft", "fortnite", "league of legends", "valorant",

    # 图书/写作
    "books", "book list", "best novels", "nonfiction", "audiobooks", "writing", "story ideas",
    "poetry", "quotes",

    # 时尚/家居
    "fashion", "outfit ideas", "street style", "skincare", "hair care", "home decor",
    "interior design", "minimalism", "cleaning tips",

    # 美食/饮食扩展
    "healthy recipe", "meal prep", "air fryer", "soup", "pasta", "pizza", "salad", "bbq",

    # 科技开发/编程（会更随机一些）
    "python", "python async", "javascript", "typescript", "react", "nodejs", "docker",
    "linux", "powershell", "git", "api", "json", "automation", "web scraping",

    # 旅行目的地/文化
    "japan travel", "korea travel", "italy travel", "paris", "london", "new york",
    "street food", "culture", "festival",

    # AI / 热点科技
    "chatgpt", "gpt-4", "gemini ai", "copilot", "midjourney", "stable diffusion", "ai news",
    "machine learning", "deep learning", "computer vision", "nlp", "data science", "kaggle",

    # 经济/理财
    "personal finance", "side hustle", "mortgage rates", "housing market", "bond yield",
    "crypto price", "bitcoin", "ethereum", "stablecoin", "defi", "blockchain use case",

    # 职场/效率
    "resume tips", "interview questions", "career change", "remote work", "project management",
    "kanban", "scrum", "product roadmap", "meeting notes template", "time blocking",

    # 学习中文/本地化
    "中文学习", "拼音练习", "汉字笔顺", "唐诗三百首", "宋词", "成语故事", "古诗词解释",
    "中国历史朝代", "三国演义", "水浒传", "红楼梦",

    # 生活服务/实用
    "汇率换算", "火车票查询", "飞机票打折", "天气预报 明天", "菜谱 家常", "网购优惠",
    "手机评测", "路由器设置", "宽带测速",

    # 兴趣爱好
    "摄影技巧", "相机参数", "吉他和弦", "钢琴入门", "绘画教程", "手帐", "模型涂装",
    "露营装备", "徒步路线", "骑行训练",

    # 健康扩展
    "低脂餐", "增肌训练", "心率区间", "跑步配速", "马拉松训练计划", "颈椎放松",
    "护眼 tips", "喝水提醒",

    # 影视/剧集
    "netflix ranking", "disney plus", "hbo series", "kdrama", "cdrama", "imdb top",
    "影评 解读", "预告片",

    # 季节/节日
    "chinese new year", "lantern festival", "mid autumn", "dragon boat festival", "valentines day ideas",
    "halloween costume", "christmas markets", "new year resolution",

    # 本地化生活
    "上海天气", "北京地铁", "广州美食", "深圳科技园", "杭州旅游", "成都火锅", "西安古迹", "武汉樱花",

    # 电商/比价
    "京东优惠", "淘宝双11", "拼多多砍价", "黑五折扣", "prime day deals", "price comparison", "coupon code",

    # 硬件/DIY
    "组装电脑", "显卡天梯", "cpu 性能排行", "机械键盘", "3d 打印 入门", "树莓派 项目", "arduino 教程",

    # 开发框架/工具
    "fastapi", "django", "flask", "langchain", "pytorch", "tensorflow", "pandas tutorial", "numpy cheat sheet",

    # 商业/管理
    "swot analysis", "business model canvas", "okr 示例", "stakeholder map", "marketing plan", "seo checklist",
    "a/b testing", "customer journey",

    # 环保/可持续
    "solar panel cost", "ev tax credit", "carbon footprint", "recycling guide", "food waste tips", "sustainable fashion",

    # 家庭/育儿/教育
    "parenting tips", "儿童绘本", "早教 游戏", "儿童编程", "数学思维训练", "科学小实验", "亲子旅行",

    # 求职/证书/考试
    "leetcode", "system design", "coding interview", "behavioral questions", "简历模板", "公务员考试", "雅思口语",
    "托福词汇", "四六级真题", "CPA 考试", "PMP 备考",

    # 修理/排障
    "windows 蓝屏", "电脑重装", "excel 公式", "word 排版", "打印机故障", "网络延迟 高", "路由器拨号失败",

    # 旅行细分/攻略
    "北海道 自驾", "冲绳 潜水", "普吉岛 浮潜", "巴厘岛 蜜月", "瑞士 火车 pass", "冰岛 自驾环岛",
    "纽约 博物馆", "巴黎 卢浮宫 预约", "伦敦 大英博物馆",

    # 美食细分
    "手冲咖啡", "精品咖啡豆", "烘焙配方", "酵母面包", "寿司做法", "川菜家常", "粤菜 蒸鱼",
    "甜品食谱", "低糖甜品",

    # 运动细分
    "无氧训练计划", "HIIT 训练", "壶铃训练", "普拉提", "瑜伽体式", "羽毛球技巧", "网球发球",
    "游泳换气", "滑雪入门",

    # 小众兴趣/冷知识
    "天文观星", "流星雨时间", "星座故事", "冷知识 随机", "趣味数学", "谜语答案", "桌游推荐",
    "油管趋势", "reddit hot topics",

    # 便民/效率工具
    "markdown 教程", "正则表达式 示例", "表情包下载", "pdf 合并", "图片压缩 在线", "录屏 软件",
    "windows 快捷键", "截图工具",

    # 金融市场细分
    "美联储议息", "cpi 数据", "非农就业", "纳斯达克走势", "标普500 指数", "港股通", "a股行情",
    "黄金价格", "原油价格", "外汇汇率",

    # 城市/本地出行
    "共享单车 价格", "打车券", "停车收费", "新能源 绿牌 政策", "限行 查询",

    # 购物指南/测评
    "显示器 推荐", "蓝牙耳机 评测", "降噪耳机 对比", "行李箱 20寸", "旅行背包 30L",
    "机械键盘 热插拔", "人体工学 椅子", "颈枕 评测",

    # 效率与组织
    "gtd 方法", "bullet journal", "第二大脑 笔记", "obsidian 模板", "notion dashboard",

    # 编程工具链
    "vscode shortcuts", "git rebase", "git stash 用法", "docker compose 示例", "kubernetes 基础",
    "helm chart", "ci cd pipeline", "github actions",

    # 设计/创意
    "color palette generator", "font pairing", "icon pack free", "figma tutorial", "ui kit", "logo 设计 灵感",

    # 语言学习细分
    "西语基础", "法语入门", "日语五十音", "韩语发音", "德语词汇", "西班牙语听力", "英语口音练习",

    # 生活小技巧/安全
    "房屋除湿", "驱蚊 方法", "急救常识", "心肺复苏 cpr", "家庭应急包", "网络诈骗 识别",

    # 宠物/园艺
    "猫咪驱虫", "狗粮 成分", "猫砂 选择", "多肉养护", "阳台种菜", "花卉浇水 频率",

    # 文化/艺术扩展
    "国画 入门", "书法 笔画", "古典音乐 曲目", "钢琴名曲", "艺术展 资讯", "摄影后期 教程",
]


def generate_random_query() -> str:
    """生成随机搜索词（关键词 + 随机串）。"""
    keyword = random.choice(SEARCH_KEYWORDS)
    random_string = "".join(random.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=8))
    return f"{keyword} {random_string}"


def prepare_cookies_for_playwright(cookies: list) -> list:
    """清理/规范化 Cookie，避免 Playwright add_cookies / storage_state 注入失败。

    Playwright 约束：cookie 只能是 url，或 domain+path，二者不能混用。
    """
    prepared: list[dict] = []
    for raw in cookies or []:
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        item = {k: v for k, v in raw.items() if k not in {"partitionKey", "_crHasCrossSiteAncestor"}}
        name = str(item.get("name") or "")
        same_site = item.get("sameSite")
        if same_site not in ("Strict", "Lax", "None"):
            item.pop("sameSite", None)

        # __Host- / __Secure-：优先用 url（不能同时带 path/domain）
        if name.startswith("__Host-") or name.startswith("__Secure-"):
            domain = str(item.pop("domain", "") or "").lstrip(".")
            item.pop("path", None)
            item["secure"] = True
            item["url"] = f"https://{domain}/" if domain else "https://login.live.com/"
        elif item.get("url"):
            # 有 url 时去掉 domain/path，避免 “either url or path” 报错
            item.pop("domain", None)
            item.pop("path", None)
        elif item.get("domain"):
            if not item.get("path"):
                item["path"] = "/"
        else:
            item["url"] = "https://rewards.bing.com/"

        # Playwright: session cookie 用 -1；非法值直接去掉让其成为 session
        exp = item.get("expires")
        if exp is not None:
            try:
                exp_f = float(exp)
                if exp_f > 0 and exp_f < 10_000_000_000:
                    item["expires"] = exp_f
                elif exp_f <= 0:
                    item["expires"] = -1
                else:
                    item.pop("expires", None)
            except Exception:
                item.pop("expires", None)

        prepared.append(item)
    return prepared


def load_auth_state(path: Path) -> dict:
    """读取账号会话文件，兼容旧版纯 cookie 数组与 Playwright storage_state。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, list):
        return {"cookies": prepare_cookies_for_playwright(data), "origins": []}
    if isinstance(data, dict):
        cookies = data.get("cookies") or []
        origins = data.get("origins") or []
        return {
            "cookies": prepare_cookies_for_playwright(cookies),
            "origins": origins,
        }
    raise ValueError(f"无法识别的会话文件格式: {path}")


def read_account_meta(path: Path) -> dict:
    """读取会话文件中的账号元数据（若有）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    if isinstance(data, dict) and isinstance(data.get("_account"), dict):
        return dict(data["_account"])
    return {}


def cookie_identity_key(cookies: list) -> Optional[str]:
    """从 Cookie 生成稳定账号指纹，用于去重。"""
    by_name: dict[str, str] = {}
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        name = c.get("name")
        value = c.get("value")
        if isinstance(name, str) and isinstance(value, str) and value:
            by_name[name] = value

    anon = by_name.get("ANON") or ""
    m = re.search(r"(?:^|&)A=([^&]+)", anon)
    if m and m.group(1):
        return f"anon:{m.group(1)}"

    for key in ("MSPAuth", "RPSSecAuth", "__Host-MSAAUTH"):
        val = by_name.get(key) or ""
        if val and val.lower() != "disabled" and len(val) >= 12:
            return f"{key.lower()}:{val[:48]}"
    return None


def account_identity_from_file(path: Path) -> Optional[str]:
    """读取已有会话文件的稳定账号指纹。"""
    meta = read_account_meta(path)
    key = meta.get("key")
    if isinstance(key, str) and key.strip():
        return key.strip()
    try:
        state = load_auth_state(path)
        return cookie_identity_key(state.get("cookies") or [])
    except Exception:
        return None


def find_account_files_by_identity(cookies_dir: Path, identity_key: str) -> list[Path]:
    """找出同一账号指纹的所有会话文件。"""
    if not identity_key:
        return []
    matches: list[Path] = []
    for p in sorted(Path(cookies_dir).glob("*.json")):
        try:
            if account_identity_from_file(p) == identity_key:
                matches.append(p)
        except Exception:
            continue
    return matches


def dedupe_account_files(cookies_dir: Path) -> list[tuple[Path, list[Path]]]:
    """扫描目录，按账号指纹去重：保留最新文件，删除其余副本。"""
    cookies_dir = Path(cookies_dir)
    groups: dict[str, list[Path]] = {}
    for p in sorted(cookies_dir.glob("*.json")):
        key = account_identity_from_file(p)
        if not key:
            continue
        groups.setdefault(key, []).append(p)

    results: list[tuple[Path, list[Path]]] = []
    for key, files in groups.items():
        if len(files) <= 1:
            continue
        files_sorted = sorted(files, key=lambda x: x.stat().st_mtime, reverse=True)
        keep = files_sorted[0]
        removed: list[Path] = []
        for p in files_sorted[1:]:
            try:
                p.unlink()
                removed.append(p)
            except Exception:
                continue
        if removed:
            results.append((keep, removed))
    return results


async def apply_auth_state(context, path: Path) -> None:
    """把会话文件注入到已有 BrowserContext。"""
    state = load_auth_state(path)
    cookies = state.get("cookies") or []
    if cookies:
        await context.add_cookies(cookies)


async def save_auth_state(context, path: Path, account: dict | None = None) -> None:
    """保存完整 storage_state（cookies + origins）。

    落盘保持 Playwright 原始格式，并可选写入 `_account` 元数据；加载时会忽略该字段。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = await context.storage_state()
    if account:
        state["_account"] = {
            "name": account.get("name"),
            "key": account.get("key"),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


_JUNK_EMAIL_RE = re.compile(
    r"(noreply|no-reply|donotreply|privacy|support|example|test|w3\.org|schema\.org|"
    r"sentry|github|webpack|localhost)",
    re.I,
)


def _looks_like_user_email(value: str) -> bool:
    v = (value or "").strip().lower()
    if not v or "@" not in v or len(v) > 80:
        return False
    if _JUNK_EMAIL_RE.search(v):
        return False
    if v.endswith((".png", ".jpg", ".jpeg", ".gif", ".js", ".css", ".svg")):
        return False
    return True


def _is_generated_account_name(name: str) -> bool:
    n = (name or "").strip()
    return bool(
        re.match(r"^(account|user)_\d{8}_\d{6}$", n)
        or re.match(r"^user_[0-9a-f]{6,}$", n, re.I)
    )


async def resolve_account_identity(page, context, cookies_dir: Path | None = None) -> dict:
    """解析展示名 + 稳定去重 key。

    优先邮箱；其次已有会话文件名；再退到 Cookie 指纹。
    避免解析失败时落到 account_时间戳，把原邮箱账号「改名」。
    """
    display_name = None
    email = None

    async def _scrape_emails_from_page(p) -> list[str]:
        try:
            scraped = await p.evaluate(
                """() => {
                  const body = (document.body && document.body.innerText) || '';
                  const html = document.documentElement ? document.documentElement.innerHTML : '';
                  const emailRe = /[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}/ig;
                  const emails = [];
                  for (const src of [body, html]) {
                    const found = src.match(emailRe) || [];
                    for (const e of found) {
                      const low = String(e || '').toLowerCase();
                      if (!low || emails.includes(low)) continue;
                      emails.push(low);
                    }
                  }
                  return emails;
                }"""
            )
        except Exception:
            return []
        out = []
        for e in scraped or []:
            s = str(e).lower()
            if _looks_like_user_email(s) and s not in out:
                out.append(s)
        return out

    # 1) 当前页可见邮箱
    for e in await _scrape_emails_from_page(page):
        email = e
        display_name = e
        break

    # 2) Me Control / 展开头像
    if not email:
        for sel in (
            "#mectrl_currentAccount_secondary",
            "#mectrl_currentAccount_primary",
            "#mectrl_name",
            "button#mectrl_main_trigger",
            "#mectrl_main_trigger",
        ):
            try:
                el = await page.query_selector(sel)
                if not el:
                    continue
                if "trigger" in sel:
                    try:
                        await el.click(timeout=1500)
                        await page.wait_for_timeout(800)
                    except Exception:
                        pass
                    for e in await _scrape_emails_from_page(page):
                        email = e
                        display_name = e
                        break
                    if email:
                        break
                    continue
                text = (await el.text_content() or "").strip()
                if text and _looks_like_user_email(text):
                    email = text.lower()
                    display_name = email
                    break
                if text and not display_name:
                    display_name = text
            except Exception:
                continue

    # 3) 仍无邮箱：去 account.microsoft.com 再刮一次
    if not email:
        try:
            await page.goto(
                "https://account.microsoft.com/",
                wait_until="domcontentloaded",
                timeout=25000,
            )
            await page.wait_for_timeout(2000)
            for e in await _scrape_emails_from_page(page):
                email = e
                display_name = e
                break
            try:
                await page.goto(
                    "https://rewards.bing.com/dashboard",
                    wait_until="domcontentloaded",
                    timeout=25000,
                )
            except Exception:
                pass
        except Exception:
            pass

    # 4) Cookie 指纹
    try:
        cookies = await context.cookies()
    except Exception:
        cookies = []
    identity_key = f"email:{email.lower()}" if email else cookie_identity_key(cookies)

    # 5) 指纹对上已有文件时，沿用原邮箱名（重新登录最关键）
    if cookies_dir and identity_key:
        try:
            for p in find_account_files_by_identity(Path(cookies_dir), identity_key):
                meta = read_account_meta(p)
                stem = p.stem
                meta_email = meta.get("email") if isinstance(meta.get("email"), str) else None
                if meta_email and _looks_like_user_email(meta_email):
                    email = meta_email.lower()
                    display_name = email
                    identity_key = f"email:{email}"
                    break
                if "@" in stem and _looks_like_user_email(stem):
                    email = stem.lower()
                    display_name = email
                    identity_key = f"email:{email}"
                    break
                if (
                    not display_name
                    and meta.get("name")
                    and not _is_generated_account_name(str(meta.get("name")))
                ):
                    display_name = str(meta.get("name"))
        except Exception:
            pass

    if not display_name and identity_key:
        if identity_key.startswith("email:"):
            display_name = identity_key.split(":", 1)[1]
        elif identity_key.startswith("anon:"):
            display_name = f"user_{identity_key.split(':', 1)[1][:8]}"
        else:
            display_name = f"user_{identity_key.split(':', 1)[-1][:8]}"

    if not display_name:
        display_name = f"account_{time.strftime('%Y%m%d_%H%M%S')}"
    if not identity_key:
        identity_key = f"name:{display_name.lower()}"

    return {
        "name": _sanitize_filename(display_name),
        "key": identity_key,
        "email": email,
    }


async def save_account_session(context, cookies_dir: Path, account: dict) -> tuple[Path, list[Path]]:
    """按账号指纹去重保存：覆盖已有文件，并删除同账号的其它副本。"""
    cookies_dir = Path(cookies_dir)
    cookies_dir.mkdir(parents=True, exist_ok=True)

    name = _sanitize_filename(account.get("name") or "account")
    key = account.get("key") or f"name:{name.lower()}"
    preferred = cookies_dir / f"{name}.json"

    matches = find_account_files_by_identity(cookies_dir, key)
    # 也把同名文件算进去（即使还没有写入 key）
    if preferred.exists() and preferred not in matches:
        matches.append(preferred)

    target = preferred
    if matches:
        # 优先覆盖已有同名；否则覆盖最早那个
        same_name = [p for p in matches if p.name.lower() == preferred.name.lower()]
        target = same_name[0] if same_name else matches[0]

    # 新名是 account_时间戳，但旧文件已是邮箱：绝不要改名成时间戳
    if matches and _is_generated_account_name(name):
        better = None
        for p in matches:
            if "@" in p.stem and _looks_like_user_email(p.stem):
                better = p
                break
            meta = read_account_meta(p)
            meta_name = str(meta.get("name") or "")
            if meta_name and not _is_generated_account_name(meta_name):
                better = p
                name = _sanitize_filename(meta_name)
                break
        if better is not None:
            target = better
            preferred = target

    # 期望名是更好的邮箱名时，才允许改到 preferred
    if target.resolve() != preferred.resolve() and not _is_generated_account_name(preferred.stem):
        other_key = account_identity_from_file(preferred) if preferred.exists() else None
        if (not preferred.exists()) or other_key in (None, key):
            target = preferred

    save_name = target.stem if (_is_generated_account_name(name) and "@" in target.stem) else name
    await save_auth_state(
        context,
        target,
        account={
            "name": save_name,
            "key": key,
            "email": account.get("email"),
        },
    )

    removed: list[Path] = []
    for p in find_account_files_by_identity(cookies_dir, key):
        if p.resolve() == target.resolve():
            continue
        try:
            p.unlink()
            removed.append(p)
        except Exception:
            continue

    return target, removed



_earn_progress_cache: dict = {"ts": 0.0, "data": None, "ver": 5, "owner": None}
_EARN_PROGRESS_TTL_SEC = 45.0
_EARN_PROGRESS_VER = 5


def _normalize_streaks(raw_streaks) -> list:
    out = []
    for s in raw_streaks or []:
        if not isinstance(s, dict):
            continue
        out.append(
            {
                "id": s.get("id"),
                "name": s.get("name"),
                "title": s.get("title"),
                "day": s.get("day"),
                "day_total": s.get("day_total", s.get("dayTotal")),
                "goal_cur": s.get("goal_cur", s.get("goalCur")),
                "goal_max": s.get("goal_max", s.get("goalMax")),
            }
        )
    return out


def _normalize_stamps(raw_stamps) -> dict:
    if not isinstance(raw_stamps, dict):
        return {"current": None, "total": None, "reward": None}
    return {
        "current": raw_stamps.get("current"),
        "total": raw_stamps.get("total"),
        "reward": raw_stamps.get("reward"),
    }


async def _wait_earn_page_ready(page, timeout_sec: float = 20.0) -> bool:
    """等赚取页真正渲染；OAuth 重定向 / Passkey 中断时自动等待或跳过。"""
    deadline = time.monotonic() + max(3.0, timeout_sec)
    while time.monotonic() < deadline:
        try:
            url = page.url or ""
        except Exception:
            url = ""
        if _url_is_passkey_interrupt(url):
            try:
                await _click_passkey_skip(page)
            except Exception:
                pass
            await page.wait_for_timeout(900)
            continue
        if _url_is_auth_flow(url) or "rewards.bing.com/earn" not in url:
            await page.wait_for_timeout(700)
            continue
        try:
            ready = await page.evaluate(
                """() => {
                  const t = (document.body && document.body.innerText) || '';
                  // 骨架页也有「连续打卡任务 / 日常任务」，必须看到今日积分和具体天数才算渲染完成
                  return /今日积分/.test(t) && /第\\s*\\d+\\s*天/.test(t);
                }"""
            )
        except Exception:
            ready = False
        if ready:
            await page.wait_for_timeout(500)
            return True
        await page.wait_for_timeout(700)
    return False


async def scrape_earn_page_progress(page, *, force: bool = False) -> dict:
    """从赚取页抓连续打卡 / 印章奖励 / 日常任务。短缓存避免高频刷新反复跳转。"""
    now = time.time()
    cached = _earn_progress_cache.get("data")
    # 缓存是全局的，必须绑定同一个 page，否则多账号并发刷新会串数据
    owner = _earn_progress_cache.get("owner")
    if owner is None or owner() is not page:
        cached = None
    if (
        not force
        and cached is not None
        and _earn_progress_cache.get("ver") == _EARN_PROGRESS_VER
        and (now - float(_earn_progress_cache.get("ts") or 0)) < _EARN_PROGRESS_TTL_SEC
    ):
        return cached

    result = {
        "pending": 0,
        "done": 0,
        "pointsPending": 0,
        "streaks": [],
        "stamps": {"current": None, "total": None, "reward": None},
        "todayPoints": None,
    }
    try:
        cur = ""
        try:
            cur = page.url or ""
        except Exception:
            cur = ""
        if _url_is_auth_flow(cur):
            # OAuth/Passkey 中断页：先落到已登录仪表盘，否则下面的跳转会被重定向链吞掉
            try:
                await ensure_rewards_session(page, timeout_ms=30000)
            except Exception:
                pass
            try:
                cur = page.url or ""
            except Exception:
                cur = ""

        if "rewards.bing.com/earn" not in cur:
            # 用 commit 而不是 DOMCONTENTLOADED：OAuth 重定向会替换导航，
            # 让 goto 一直等不到 domcontentloaded 而超时（超时后页面其实已渲染）。
            try:
                await page.goto(
                    "https://rewards.bing.com/earn", wait_until="commit", timeout=45000
                )
            except Exception:
                pass
            ready = await _wait_earn_page_ready(page)
            if not ready:
                # OAuth 跳转后 SPA 会停在骨架页（无今日积分/天数），reload 一次通常能拿到数据
                try:
                    await page.reload(wait_until="commit", timeout=45000)
                except Exception:
                    pass
                await _wait_earn_page_ready(page)
        else:
            await page.wait_for_timeout(400)
            if not await _wait_earn_page_ready(page, timeout_sec=4.0):
                # 已停在 /earn 但仍是骨架页（上次 OAuth 跳转留下的半成品），reload 一次
                try:
                    await page.reload(wait_until="commit", timeout=45000)
                except Exception:
                    pass
                await _wait_earn_page_ready(page, timeout_sec=12.0)

        earn_extra = await page.evaluate(
            """() => {
              const norm = (s) => (s || '').trim().replace(/\\s+/g, ' ');
              const yOf = (el) => {
                try { return el.getBoundingClientRect().top + window.scrollY; }
                catch (e) { return 0; }
              };
              const body = norm(document.body && document.body.innerText);

              let heading = null;
              for (const el of document.querySelectorAll('h1,h2,h3,h4,h5,h6,div,span,p')) {
                const own = norm(el.innerText || '');
                if (own === '日常任务' || (own.startsWith('日常任务') && own.length <= 12)) {
                  heading = el; break;
                }
              }
              let pending = 0, done = 0, pointsPending = 0;
              if (heading) {
                const headingY = yOf(heading);
                const nextRe = /^(每日任务|每日活动|更多活动|探索|游戏|必应搜索|邀请|连续打卡|Redeem|More activities|Daily set)/i;
                let nextY = Infinity;
                for (const el of document.querySelectorAll('h1,h2,h3,h4,h5,h6,div,span,p')) {
                  const own = norm(el.innerText || '');
                  if (!own || own.length > 28 || own.startsWith('日常任务')) continue;
                  if (!nextRe.test(own)) continue;
                  const y = yOf(el);
                  if (y > headingY + 20 && y < nextY) nextY = y;
                }
                const seen = new Set();
                for (const el of document.querySelectorAll('a[href], button, [role="link"], [role="button"]')) {
                  const y = yOf(el);
                  if (y < headingY - 4 || y >= nextY) continue;
                  let scope = el;
                  for (let i = 0; i < 5; i++) {
                    const p = scope.parentElement;
                    if (!p) break;
                    const pt = norm(p.innerText || '');
                    if (pt.length > 0 && pt.length <= 220 && !pt.startsWith('日常任务')) scope = p;
                    else break;
                  }
                  const nearby = norm(scope.innerText || '').slice(0, 220);
                  const key = nearby.slice(0, 80);
                  if (!key || seen.has(key)) continue;
                  seen.add(key);
                  const m = nearby.match(/\\+\\s*(\\d+)/);
                  if (m) { pending += 1; pointsPending += Number(m[1]) || 0; }
                  else if (/(已完成|completed|已领取)/i.test(nearby)) done += 1;
                }
              }


              // 连续打卡：在分区内按「第x天」卡片分类（Edge 用「分钟:」识别）
              const streaks = [];
              const seenIds = new Set();
              const classify = (t) => {
                if (/分钟\\s*[:：]/.test(t) || (/Edge/i.test(t) && /浏览器/.test(t)) || /Edge\\s*浏览器连续打卡/.test(t) || /Edge浏览器连续打卡/.test(t)) {
                  return { id: 'edge', name: 'Edge', goalRe: /分钟\\s*[:：]\\s*(\\d+)\\s*\\/\\s*(\\d+)/ };
                }
                if (/签到\\s*[:：]/.test(t) || /必应应用连续打卡/.test(t)) {
                  return { id: 'bing_app', name: '应用', goalRe: /签到\\s*[:：]\\s*(\\d+)\\s*\\/\\s*(\\d+)/ };
                }
                if (/每日连续打卡活动/.test(t) || (/活动\\s*[:：]/.test(t) && /连续打卡/.test(t))) {
                  return { id: 'daily_activity', name: '活动', goalRe: /活动\\s*[:：]\\s*(\\d+)\\s*\\/\\s*(\\d+)/ };
                }
                if (/必应搜索连续打卡/.test(t) || (/搜索\\s*[:：]/.test(t) && /连续打卡/.test(t))) {
                  return { id: 'bing_search', name: '搜索', goalRe: /搜索\\s*[:：]\\s*(\\d+)\\s*\\/\\s*(\\d+)/ };
                }
                return null;
              };

              const streakCandidates = [];
              for (const el of document.querySelectorAll('a, div, section, article, li, button')) {
                const txt = norm(el.innerText || '');
                if (!/第\\s*\\d+\\s*天/.test(txt)) continue;
                if (txt.length < 10 || txt.length > 420) continue;
                if (!/(搜索\\s*[:：]|活动\\s*[:：]|分钟\\s*[:：]|签到\\s*[:：]|连续打卡|Edge)/i.test(txt)) continue;
                const kind = classify(txt);
                if (!kind) continue;
                streakCandidates.push({ el, txt, kind, len: txt.length });
              }
              // 同 id 取最短文案（更接近单卡）
              streakCandidates.sort((a, b) => a.len - b.len);
              for (const c of streakCandidates) {
                if (seenIds.has(c.kind.id)) continue;
                const dayM = c.txt.match(/第\\s*(\\d+)\\s*天\\s*\\/\\s*共\\s*(\\d+)\\s*天/);
                const goalM = c.txt.match(c.kind.goalRe);
                seenIds.add(c.kind.id);
                streaks.push({
                  id: c.kind.id,
                  name: c.kind.name,
                  title: c.kind.name,
                  day: dayM ? Number(dayM[1]) : null,
                  dayTotal: dayM ? Number(dayM[2]) : null,
                  goalCur: goalM ? Number(goalM[1]) : null,
                  goalMax: goalM ? Number(goalM[2]) : null,
                });
              }

              // 正文兜底：Edge 标题可能带特殊空格
              if (!seenIds.has('edge')) {
                const edgeRe = /Edge\\s*浏览器连续打卡[\\s\\S]{0,280}?第\\s*(\\d+)\\s*天\\s*\\/\\s*共\\s*(\\d+)\\s*天[\\s\\S]{0,120}?分钟\\s*[:：]\\s*(\\d+)\\s*\\/\\s*(\\d+)/i;
                const em = body.match(edgeRe);
                if (em) {
                  streaks.push({
                    id: 'edge', name: 'Edge', title: 'Edge',
                    day: Number(em[1]), dayTotal: Number(em[2]),
                    goalCur: Number(em[3]), goalMax: Number(em[4]),
                  });
                  seenIds.add('edge');
                } else {
                  const em2 = body.match(/分钟\\s*[:：]\\s*(\\d+)\\s*\\/\\s*(\\d+)/);
                  const em3 = body.match(/Edge[\\s\\S]{0,200}?第\\s*(\\d+)\\s*天\\s*\\/\\s*共\\s*(\\d+)\\s*天/i);
                  if (em2 || em3) {
                    streaks.push({
                      id: 'edge', name: 'Edge', title: 'Edge',
                      day: em3 ? Number(em3[1]) : null,
                      dayTotal: em3 ? Number(em3[2]) : null,
                      goalCur: em2 ? Number(em2[1]) : null,
                      goalMax: em2 ? Number(em2[2]) : null,
                    });
                    seenIds.add('edge');
                  }
                }
              }

              // 印章：进行中是「赚取 N 个印章」+ 圆点网格；集齐后网格空白，文案变
              // 「很好。已收集所有 12 个印章，赚取了 1,000 点奖励积分。」
              const stamps = { current: null, total: null, reward: null };
              const totalM =
                body.match(/已收集所有\\s*(\\d+)\\s*个印章/) ||
                body.match(/赚取\\s*(\\d+)\\s*个印章/) ||
                body.match(/(\\d+)\\s*个印章/);
              if (totalM) stamps.total = Number(totalM[1]);

              // 集齐完成态：优先直接记满
              const doneStamp =
                body.match(/已收集所有\\s*(\\d+)\\s*个印章/) ||
                body.match(/很好[。.\\s]*已收集所有\\s*(\\d+)\\s*个印章/);
              if (doneStamp) {
                const n = Number(doneStamp[1]);
                if (Number.isFinite(n) && n > 0) {
                  stamps.current = n;
                  stamps.total = n;
                }
                const rewarded = body.match(/赚取了\\s*([\\d,]+)\\s*点/);
                if (rewarded) stamps.reward = Number(String(rewarded[1]).replace(/,/g, ''));
              }

              let stampCard = null;
              let stampCardScore = 1e9;
              for (const el of document.querySelectorAll('a, div, section, article')) {
                const t = norm(el.innerText || '');
                if (!/个印章/.test(t)) continue;
                if (!/(奖励|已收集所有|赚取)/.test(t)) continue;
                if (t.length < 8 || t.length > 420) continue;
                if (t.length < stampCardScore) {
                  stampCard = el;
                  stampCardScore = t.length;
                  const rm =
                    t.match(/([\\d,]+)\\s*奖励/) ||
                    t.match(/赚取了\\s*([\\d,]+)\\s*点/);
                  if (rm) stamps.reward = Number(String(rm[1]).replace(/,/g, ''));
                  if (!stamps.total) {
                    const tm =
                      t.match(/已收集所有\\s*(\\d+)\\s*个印章/) ||
                      t.match(/赚取\\s*(\\d+)\\s*个印章/) ||
                      t.match(/(\\d+)\\s*个印章/);
                    if (tm) stamps.total = Number(tm[1]);
                  }
                  // 卡内完成文案
                  if (stamps.current == null && /已收集所有\\s*\\d+\\s*个印章/.test(t)) {
                    const dm = t.match(/已收集所有\\s*(\\d+)\\s*个印章/);
                    if (dm) {
                      stamps.current = Number(dm[1]);
                      if (!stamps.total) stamps.total = stamps.current;
                    }
                  }
                }
              }
              // 文案节点可能不含圆点，向上扩到能包住印章网格的容器
              if (stampCard) {
                let node = stampCard;
                for (let i = 0; i < 5 && node.parentElement; i++) {
                  const parent = node.parentElement;
                  const pt = norm(parent.innerText || '');
                  if (pt.length > 700) break;
                  const svgs = parent.querySelectorAll('svg, img').length;
                  const boxes = parent.querySelectorAll('div, span, button').length;
                  if (svgs >= 8 || boxes >= 20) {
                    stampCard = parent;
                  }
                  node = parent;
                }
              }

              // 印章已得数：优先 progressbar / JSON；再按「两行×约6个」星标网格计黑圆
              const readLum = (el) => {
                let node = el;
                for (let i = 0; i < 4 && node; i++) {
                  const bg = (getComputedStyle(node).backgroundColor || '').toLowerCase();
                  const m = bg.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?/);
                  if (m) {
                    const a = m[4] != null ? Number(m[4]) : 1;
                    if (a >= 0.08) {
                      return (Number(m[1]) + Number(m[2]) + Number(m[3])) / 3;
                    }
                  }
                  node = node.parentElement;
                }
                return null;
              };

              if (stampCard && stamps.current == null) {
                const bar = stampCard.querySelector('[role="progressbar"]');
                if (bar) {
                  const now = Number(bar.getAttribute('aria-valuenow'));
                  const max = Number(bar.getAttribute('aria-valuemax'));
                  if (Number.isFinite(now)) stamps.current = now;
                  if (Number.isFinite(max) && max > 0) stamps.total = max;
                }
              }

              if (stamps.current == null) {
                const html = document.documentElement.innerHTML || '';
                const patterns = [
                  /"earnedStamps"\\s*:\\s*(\\d+)/i,
                  /"stampsEarned"\\s*:\\s*(\\d+)/i,
                  /"completedStamps"\\s*:\\s*(\\d+)/i,
                  /"stampsCollected"\\s*:\\s*(\\d+)/i,
                  /"stampCount"\\s*:\\s*(\\d+)/i,
                ];
                for (const re of patterns) {
                  const m = html.match(re);
                  if (!m) continue;
                  const n = Number(m[1]);
                  if (!Number.isFinite(n)) continue;
                  if (stamps.total && (n < 0 || n > stamps.total)) continue;
                  stamps.current = n;
                  break;
                }
              }

              // 核心：只数印章卡里「黑色实心圆」（已得），灰框空槽不计入
              // 集齐后网格会变空白，此时不应把 current 留空
              if (stamps.current == null && stampCard) {
                const expect = stamps.total || 12;
                const seenPos = new Set();
                const darkDots = [];
                const allDots = [];
                for (const el of stampCard.querySelectorAll('div, span, button, i, svg, img')) {
                  const r = el.getBoundingClientRect();
                  if (r.width < 16 || r.width > 42 || r.height < 16 || r.height > 42) continue;
                  if (Math.abs(r.width - r.height) > 7) continue;
                  let nested = false;
                  for (const ch of Array.from(el.children || [])) {
                    const cr = ch.getBoundingClientRect();
                    if (cr.width >= 16 && cr.width <= 42 && Math.abs(cr.width - cr.height) <= 7) {
                      nested = true; break;
                    }
                  }
                  if (nested && el.tagName !== 'SVG' && el.tagName !== 'IMG') continue;
                  const key = Math.round(r.left / 2) * 2 + ':' + Math.round(r.top / 2) * 2;
                  if (seenPos.has(key)) continue;
                  seenPos.add(key);
                  const lum = readLum(el);
                  if (lum == null) continue;
                  const item = { lum, x: r.left, y: r.top, w: r.width };
                  allDots.push(item);
                  // 页面上已得印章是近黑色圆
                  if (lum <= 95) darkDots.push(item);
                }

                // 优先：黑圆数量（通常正好是已得印章）
                if (darkDots.length >= 1 && darkDots.length <= expect) {
                  stamps.current = darkDots.length;
                } else if (allDots.length >= 8) {
                  // 按两行网格，取每行最多 6 个后数黑圆
                  const ys = allDots.map((d) => d.y).sort((a, b) => a - b);
                  let splitY = ys[Math.floor(ys.length / 2)];
                  let maxGap = 0;
                  for (let i = 1; i < ys.length; i++) {
                    const gap = ys[i] - ys[i - 1];
                    if (gap > maxGap) { maxGap = gap; splitY = (ys[i] + ys[i - 1]) / 2; }
                  }
                  const rowOf = (row) => row.sort((a, b) => a.x - b.x).slice(0, 6);
                  const r1 = rowOf(allDots.filter((d) => d.y < splitY));
                  const r2 = rowOf(allDots.filter((d) => d.y >= splitY));
                  const grid = r1.concat(r2);
                  const filled = grid.filter((d) => d.lum <= 95).length;
                  if (filled >= 1 && filled <= expect) stamps.current = filled;
                } else if (darkDots.length === 0 && /已收集所有/.test(norm(stampCard.innerText || '')) && expect > 0) {
                  // 集齐后圆点网格空白：用文案总数填满
                  stamps.current = expect;
                }
                if (!stamps.total) stamps.total = expect;
              }

              const todayPts = (() => {
                const m = body.match(/今日积分\\s*([\\d,]+)/);
                return m ? Number(String(m[1]).replace(/,/g, '')) : null;
              })();
              return { pending, done, pointsPending, streaks, stamps, todayPoints: todayPts };
            }"""
        ) or {}
        today_pts = earn_extra.get("todayPoints")
        result = {
            "pending": int(earn_extra.get("pending") or 0),
            "done": int(earn_extra.get("done") or 0),
            "pointsPending": int(earn_extra.get("pointsPending") or 0),
            "streaks": _normalize_streaks(earn_extra.get("streaks")),
            "stamps": _normalize_stamps(earn_extra.get("stamps")),
            "todayPoints": int(today_pts) if isinstance(today_pts, (int, float)) else None,
        }
        has_progress = bool(result["streaks"]) or result["stamps"].get("current") is not None
        if has_progress:
            _earn_progress_cache["ts"] = now
            _earn_progress_cache["data"] = result
            _earn_progress_cache["ver"] = _EARN_PROGRESS_VER
            _earn_progress_cache["owner"] = weakref.ref(page)
        elif cached is not None and _earn_progress_cache.get("ver") == _EARN_PROGRESS_VER:
            # 页面未渲染完就抓会得到空结果，别污染缓存
            return cached
    except Exception:
        if cached is not None and _earn_progress_cache.get("ver") == _EARN_PROGRESS_VER:
            return cached
    return result


_PASSKEY_SKIP_LABELS = (
    "取消",
    "跳过",
    "暂时跳过",
    "稍后再说",
    "以后再说",
    "暂不",
    "不用了",
    "Cancel",
    "Skip",
    "Not now",
    "Later",
    "No thanks",
)


def _url_is_passkey_interrupt(url: str) -> bool:
    """Passkey/密钥设置中断页：应点「取消」跳过。"""
    u = (url or "").lower()
    return any(
        x in u
        for x in (
            "passkey",
            "fido/create",
            "interrupt/passkey",
            "account.live.com/interrupt",
        )
    )


def _url_is_auth_flow(url: str) -> bool:
    """OAuth / Passkey 整段跳转（等待结算，Passkey 才点取消）。"""
    u = (url or "").lower()
    return _url_is_passkey_interrupt(u) or any(
        x in u
        for x in (
            "login.live.com",
            "login.microsoft.com",
            "oauth20_authorize",
        )
    )


def _body_looks_like_interactive_login(body: str) -> bool:
    """登录域上需要用户动手的页面：验证码/选帐户/输密码等（会话已不能静默续用）。"""
    b = body or ""
    return any(
        m in b
        for m in (
            "获取用于登录的代码",
            "发送验证码",
            "验证你的身份",
            "选择帐户",
            "使用其他帐户",
            "输入密码",
            "请输入密码",
            "Enter password",
            "Verify your identity",
            "Send code",
            "Pick an account",
            "Use another account",
            "Create one",
            "创建帐户",
        )
    )


async def _click_passkey_skip(page) -> bool:
    for label in _PASSKEY_SKIP_LABELS:
        try:
            loc = page.get_by_role("button", name=label)
            if await loc.count() > 0 and await loc.first.is_visible():
                await loc.first.click(timeout=2000)
                return True
        except Exception:
            pass
        try:
            loc = page.get_by_text(label, exact=True)
            if await loc.count() > 0 and await loc.first.is_visible():
                await loc.first.click(timeout=2000)
                return True
        except Exception:
            pass
    try:
        await page.keyboard.press("Escape")
    except Exception:
        pass
    return False


async def ensure_rewards_session(page, *, timeout_ms: int = 45000) -> str:
    """打开 Rewards 并越过 OAuth / Passkey「设置密钥」中断，落到已登录仪表盘。

    近年微软常在进 Rewards 前弹出 fido/create；不点「取消」时页面会话不完整，
    且 scrape 的 evaluate 会被导航打断（Execution context was destroyed）。
    """
    deadline = time.monotonic() + max(5.0, timeout_ms / 1000.0)
    try:
        cur = page.url or ""
    except Exception:
        cur = ""
    if "rewards.bing.com" not in (cur or "") or _url_is_auth_flow(cur):
        try:
            await page.goto(
                "https://rewards.bing.com/dashboard",
                wait_until="commit",
                timeout=min(timeout_ms, 60000),
            )
        except Exception:
            pass

    last_url = cur or ""
    while time.monotonic() < deadline:
        try:
            url = page.url or ""
        except Exception:
            url = ""
        last_url = url or last_url

        if _url_is_passkey_interrupt(url):
            await _click_passkey_skip(page)
            await page.wait_for_timeout(1100)
            continue

        if _url_is_auth_flow(url):
            # 短暂等自动跳转；若已是验证码/选帐户/密码页，说明会话失效需人手登录
            try:
                body = ((await page.inner_text("body", timeout=2500)) or "")[:900]
            except Exception:
                body = ""
            if _body_looks_like_interactive_login(body):
                raise RuntimeError("Rewards 会话已失效，请重新登录该账号")
            await page.wait_for_timeout(1100)
            continue

        if "rewards.bing.com" in url:
            try:
                await page.wait_for_load_state(DOMCONTENTLOADED, timeout=5000)
            except Exception:
                pass
            try:
                body = ((await page.inner_text("body", timeout=3500)) or "")[:900]
            except Exception as e:
                if "destroyed" in str(e).lower() or "navigation" in str(e).lower():
                    await page.wait_for_timeout(900)
                    continue
                body = ""

            if _body_looks_like_interactive_login(body) or (
                "Sign in" in body and ("Create one" in body or "Create account" in body)
            ):
                raise RuntimeError("Rewards 会话已失效，请重新登录该账号")

            if any(
                k in body
                for k in ("可用积分", "兑换", "金牌会员", "银牌会员", "积分赚取", "每日活动", "Daily set")
            ):
                return url

            await page.wait_for_timeout(900)
            continue

        await page.wait_for_timeout(900)

    # 超时仍停在登录域：按会话失效处理，避免刷新长时间无反馈
    if _url_is_auth_flow(last_url):
        raise RuntimeError("Rewards 会话已失效，请重新登录该账号")

    try:
        await page.goto(
            "https://rewards.bing.com/dashboard",
            wait_until=DOMCONTENTLOADED,
            timeout=30000,
        )
        await page.wait_for_timeout(1200)
        if _url_is_passkey_interrupt(page.url or ""):
            await _click_passkey_skip(page)
            await page.wait_for_timeout(1500)
        last_url = page.url or last_url
        if _url_is_auth_flow(last_url):
            raise RuntimeError("Rewards 会话已失效，请重新登录该账号")
        try:
            body = ((await page.inner_text("body", timeout=2500)) or "")[:900]
        except Exception:
            body = ""
        if _body_looks_like_interactive_login(body):
            raise RuntimeError("Rewards 会话已失效，请重新登录该账号")
    except RuntimeError:
        raise
    except Exception:
        pass
    return last_url


def _mark_session_failed(userinfo: dict, *, detail: str = "") -> dict:
    """页面拿不到有效积分/会话时，标需重新登录。"""
    if not isinstance(userinfo, dict):
        userinfo = {}
    userinfo["_session_api_ok"] = False
    userinfo["_auth_warning"] = (
        "会话已失效：无法从 Rewards 页面读取积分，请重新登录该账号"
        + (f"（{detail}）" if detail else "")
    )
    return userinfo


def _scrape_has_usable_session(userinfo: dict) -> bool:
    """页面抓取结果是否表明已登录且可用。"""
    if not isinstance(userinfo, dict):
        return False
    dashboard = userinfo.get("dashboard") or {}
    user_status = dashboard.get("userStatus") or {}
    if user_status.get("availablePoints") is not None:
        return True
    if user_status.get("isRewardsUser") or userinfo.get("isRewardsUser"):
        return True
    return False


# 临时探针页：活动逻辑的 _close_extra_pages 绝不能把它们当成「主页面」保留，
# 否则探针关闭后任务页会被一并关光。
_REWARDS_PROBE_PAGES: "weakref.WeakSet[object]" = weakref.WeakSet()


def mark_rewards_probe_page(page) -> None:
    try:
        _REWARDS_PROBE_PAGES.add(page)
    except Exception:
        pass


def is_rewards_probe_page(page) -> bool:
    try:
        return page in _REWARDS_PROBE_PAGES
    except Exception:
        return False


async def fetch_rewards_userinfo(context, *, timeout_ms: int = 15000, page=None):
    """从 Rewards 页面抓取用户信息。

    旧版 `/api/getuserinfo` 已废弃（网关固定 401），统一走 DOM/RSC 页面抓取。
    未传入 page 时会临时开页抓取；该页会标记为 probe，避免与每日活动关页逻辑打架。

    返回值额外字段：
    - `_session_api_ok=True`：页面抓取成功
    - `_session_api_ok=False`：页面也读不到可用会话（需重新登录）
    - `_auth_warning`：给人看的失效说明
    - `_source=page_scrape`
    """
    owns_page = False
    work_page = page
    if work_page is None:
        work_page = await context.new_page()
        mark_rewards_probe_page(work_page)
        owns_page = True

    try:
        try:
            await ensure_rewards_session(
                work_page, timeout_ms=min(max(timeout_ms, 15000) * 2, 60000)
            )
        except RuntimeError:
            raise
        except Exception:
            pass

        data = await scrape_rewards_userinfo_from_page(work_page)
        if not isinstance(data, dict) or not _scrape_has_usable_session(data):
            return _mark_session_failed(
                data if isinstance(data, dict) else {},
                detail="页面未解析到可用积分",
            )
        data["_session_api_ok"] = True
        data.pop("_auth_warning", None)
        data.pop("_api_note", None)
        return data
    finally:
        if owns_page and work_page is not None:
            try:
                await work_page.close()
            except Exception:
                pass


def _parse_balance_level_from_html(html: str) -> tuple[int | None, int | None]:
    if not html:
        return None, None
    m = re.search(r'\\*"balance\\*"\s*:\s*(\d+)\s*,\s*\\*"level\\*"\s*:\s*(\d+)', html)
    if not m:
        m = re.search(r'"balance"\s*:\s*(\d+)\s*,\s*"level"\s*:\s*(\d+)', html)
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2))


async def scrape_rewards_userinfo_from_page(page) -> dict:
    """从 Rewards 页面抓取积分信息，构造面板/搜索逻辑所需的数据结构。"""
    # 先越过 Passkey/OAuth，再统一落到 dashboard 并重试等待前端渲染
    try:
        await ensure_rewards_session(page, timeout_ms=45000)
    except RuntimeError:
        raise
    except Exception:
        pass

    last_url = ""
    balance = None
    level_num = None
    scraped = {
        "pointsText": None,
        "levelText": None,
        "searchDone": None,
        "searchTotal": None,
        "title": "",
        "url": "",
    }

    for attempt in range(5):
        try:
            cur = page.url or ""
        except Exception:
            cur = ""
        if _url_is_auth_flow(cur):
            try:
                await ensure_rewards_session(page, timeout_ms=30000)
                cur = page.url or ""
            except Exception:
                pass
        if "/dashboard" not in cur or "rewards.bing.com" not in cur or _url_is_auth_flow(cur):
            try:
                await page.goto(
                    "https://rewards.bing.com/dashboard",
                    wait_until=DOMCONTENTLOADED,
                    timeout=60000,
                )
            except Exception:
                pass
            if _url_is_passkey_interrupt(page.url or ""):
                await _click_passkey_skip(page)
                await page.wait_for_timeout(1200)
        elif attempt > 0:
            try:
                await page.reload(wait_until=DOMCONTENTLOADED, timeout=60000)
            except Exception:
                pass

        await page.wait_for_timeout(1000 + attempt * 700)

        html = ""
        try:
            html = await page.content()
        except Exception as e:
            if "destroyed" in str(e).lower() or "navigation" in str(e).lower():
                await page.wait_for_timeout(1200)
                continue
            html = ""
        balance, level_num = _parse_balance_level_from_html(html)

        try:
            scraped = await page.evaluate(
                """() => {
                  const body = (document.body && document.body.innerText) || '';
                  const num = (s) => (s == null ? null : Number(String(s).replace(/,/g, '')));
                  const norm = (s) => (s || '').trim().replace(/\\s+/g, ' ');
                  const yOf = (el) => {
                    try { return el.getBoundingClientRect().top + window.scrollY; }
                    catch (e) { return 0; }
                  };
                  // 统计某分区内：带 +分 的待做卡 / 已完成卡
                  const countSection = (titles, nextReSource) => {
                    const titleSet = (titles || []).map(norm).filter(Boolean);
                    let heading = null;
                    for (const el of document.querySelectorAll('h1,h2,h3,h4,h5,h6,div,span,p')) {
                      const own = norm(el.innerText || '');
                      if (!own || own.length > 24) continue;
                      if (titleSet.some((t) => own === t || (own.startsWith(t) && own.length <= t.length + 6))) {
                        heading = el;
                        break;
                      }
                    }
                    if (!heading) return { pending: 0, done: 0, pointsPending: 0 };
                    const headingY = yOf(heading);
                    let nextRe;
                    try { nextRe = new RegExp(nextReSource, 'i'); } catch (e) { nextRe = /^(更多|探索|游戏)/i; }
                    let nextY = Infinity;
                    for (const el of document.querySelectorAll('h1,h2,h3,h4,h5,h6,div,span,p')) {
                      const own = norm(el.innerText || '');
                      if (!own || own.length > 28) continue;
                      if (titleSet.some((t) => own === t || own.startsWith(t))) continue;
                      if (!nextRe.test(own)) continue;
                      const y = yOf(el);
                      if (y > headingY + 20 && y < nextY) nextY = y;
                    }
                    const seen = new Set();
                    let pending = 0, done = 0, pointsPending = 0;
                    for (const el of document.querySelectorAll('a[href], button, [role="link"], [role="button"]')) {
                      const y = yOf(el);
                      if (y < headingY - 4 || y >= nextY) continue;
                      let scope = el;
                      for (let i = 0; i < 5; i++) {
                        const p = scope.parentElement;
                        if (!p) break;
                        const pt = norm(p.innerText || '');
                        if (pt.length > 0 && pt.length <= 220 && !titleSet.some((t) => pt.startsWith(t))) scope = p;
                        else break;
                      }
                      const nearby = norm(scope.innerText || '').slice(0, 220);
                      if (!nearby || nearby.length < 4) continue;
                      const key = nearby.slice(0, 80);
                      if (seen.has(key)) continue;
                      seen.add(key);
                      const m = nearby.match(/\\+\\s*(\\d+)/);
                      if (m) {
                        pending += 1;
                        pointsPending += Number(m[1]) || 0;
                      } else if (/(已完成|completed|已领取)/i.test(nearby)) {
                        done += 1;
                      }
                    }
                    return { pending, done, pointsPending };
                  };

                  const pointsMatch =
                    body.match(/可用积分[^\\d]{0,40}([\\d,]{2,})/) ||
                    body.match(/([\\d,]{2,})\\s*兑换/);
                  const levelMatch = body.match(/金牌会员|银牌会员|会员/);
                  // PC 搜索进度：绝不能拿「连续打卡」里的「搜索: 0/1」当配额，
                  // 否则剩余次数会永远卡在错误值上，搜索循环停不下来。
                  let searchBlock = null;
                  let searchMatch = null;
                  let searchReliable = false;
                  const pcSearchRe = /(?:电脑搜索|PC\\s*搜索|桌面搜索|电脑\\s*搜索)[^\\n\\r]{0,48}?(\\d+)\\s*\\/\\s*(\\d+)/i;
                  const pcHit = body.match(pcSearchRe);
                  if (pcHit) {
                    searchMatch = pcHit;
                    searchReliable = true;
                    const near = body.slice(pcHit.index || 0, (pcHit.index || 0) + 80);
                    const pts = near.match(/(\\d{1,4})\\s*(?:积分|points?)/i);
                    if (pts) searchBlock = [pcHit[0], pcHit[1], pcHit[2], pts[1]];
                  } else {
                    // 裸「搜索: x/y」仅在不处于连续打卡上下文时采用
                    const bareRe = /搜索:\\s*(\\d+)\\s*\\/\\s*(\\d+)/g;
                    let m;
                    while ((m = bareRe.exec(body)) !== null) {
                      const ctx = body.slice(Math.max(0, m.index - 48), m.index + m[0].length + 24);
                      if (/连续打卡|第\\s*\\d+\\s*天\\s*\\/|共\\s*\\d+\\s*天/.test(ctx)) continue;
                      searchMatch = m;
                      searchReliable = true;
                      break;
                    }
                  }
                  const activityBlock = body.match(/每日活动[\\s\\S]{0,80}?活动:\\s*(\\d+)\\s*\\/\\s*(\\d+)[\\s\\S]{0,40}?(\\d{1,4})/);
                  const activityMatch = activityBlock || body.match(/活动:\\s*(\\d+)\\s*\\/\\s*(\\d+)/);
                  const todayPointsMatch = body.match(/今日积分\\s*([\\d,]+)/);
                  const claimableMatch = body.match(/可领取\\s*([\\d,]+)/);
                  // 首页「每日任务」
                  const dailySet = countSection(
                    ['每日任务', 'Daily set', 'Daily Set', 'Daily tasks'],
                    '^(日常任务|每日活动|更多活动|探索|游戏|必应搜索|邀请|More activities|Earn|Redeem)'
                  );
                  return {
                    pointsText: pointsMatch ? pointsMatch[1].replace(/,/g, '') : null,
                    levelText: levelMatch ? levelMatch[0] : null,
                    searchDone: searchMatch ? Number(searchMatch[1]) : null,
                    searchTotal: searchMatch ? Number(searchMatch[2]) : null,
                    searchPoints: searchBlock ? num(searchBlock[3]) : null,
                    searchReliable: !!searchReliable,
                    activityDone: activityMatch ? Number(activityMatch[1]) : null,
                    activityTotal: activityMatch ? Number(activityMatch[2]) : null,
                    activityPoints: activityBlock ? num(activityBlock[3]) : null,
                    dailySetPending: dailySet.pending,
                    dailySetDone: dailySet.done,
                    dailySetPointsPending: dailySet.pointsPending,
                    todayPoints: todayPointsMatch ? num(todayPointsMatch[1]) : null,
                    claimable: claimableMatch ? num(claimableMatch[1]) : null,
                    title: document.title || '',
                    url: location.href || '',
                    hasRewardsTitle: /Microsoft Rewards|积分商城/.test(document.title || ''),
                  };
                }"""
            )
        except Exception as e:
            if "destroyed" in str(e).lower() or "navigation" in str(e).lower():
                try:
                    await ensure_rewards_session(page, timeout_ms=25000)
                except Exception:
                    await page.wait_for_timeout(1200)
                continue
            raise
        last_url = scraped.get("url") or cur

        if balance is None and scraped.get("pointsText"):
            try:
                balance = int(str(scraped["pointsText"]).replace(",", ""))
            except Exception:
                balance = None

        if balance is not None:
            break

    if balance is None:
        raise RuntimeError(f"页面已打开但未能解析可用积分 ({last_url or 'unknown'})")

    # 再扫赚取页：日常任务 + 连续打卡 + 印章
    earn_routine = {"pending": 0, "done": 0, "pointsPending": 0}
    earn_streaks: list = []
    earn_stamps = {"current": None, "total": None, "reward": None}
    try:
        earn_extra = await scrape_earn_page_progress(page, force=True)
        earn_routine = {
            "pending": int(earn_extra.get("pending") or 0),
            "done": int(earn_extra.get("done") or 0),
            "pointsPending": int(earn_extra.get("pointsPending") or 0),
        }
        earn_streaks = earn_extra.get("streaks") or []
        earn_stamps = earn_extra.get("stamps") or earn_stamps
        # 「今日积分」只在赚取页，首页抓不到；这里补上
        if isinstance(earn_extra.get("todayPoints"), int):
            scraped["todayPoints"] = earn_extra["todayPoints"]
    except Exception:
        pass

    level_name = scraped.get("levelText") or "未知"
    if not scraped.get("levelText") and level_num is not None:
        level_name = {1: "会员", 2: "银牌会员", 3: "金牌会员"}.get(level_num, f"Level{level_num}")

    search_reliable = bool(scraped.get("searchReliable"))
    search_done = scraped.get("searchDone") if isinstance(scraped.get("searchDone"), int) else 0
    search_total = scraped.get("searchTotal") if isinstance(scraped.get("searchTotal"), int) else 0
    if not search_reliable:
        # 页面没有真正的 PC 搜索进度时，不要沿用被误匹配的值
        search_done = 0
        search_total = 0
    activity_done = scraped.get("activityDone") if isinstance(scraped.get("activityDone"), int) else 0
    activity_total = scraped.get("activityTotal") if isinstance(scraped.get("activityTotal"), int) else 0

    daily_set_pending = int(scraped.get("dailySetPending") or 0)
    daily_set_done = int(scraped.get("dailySetDone") or 0)
    daily_set_points_pending = int(scraped.get("dailySetPointsPending") or 0)
    daily_set_total = daily_set_pending + daily_set_done

    routine_pending = int((earn_routine or {}).get("pending") or 0)
    routine_done = int((earn_routine or {}).get("done") or 0)
    routine_points_pending = int((earn_routine or {}).get("pointsPending") or 0)
    routine_total = routine_pending + routine_done

    # 无 PC 搜索进度时：用「必应搜索连续打卡」当日目标（通常 0/1）作为次数配额，
    # 并标记 search_count_mode，避免再按 points_per_search=3 把 1 次夸大成 2 次。
    search_count_mode = False
    if not search_reliable or search_total <= 0:
        for s in earn_streaks or []:
            if not isinstance(s, dict):
                continue
            if s.get("id") != "bing_search" and s.get("name") not in ("搜索", "必应搜索"):
                continue
            goal_cur = s.get("goal_cur")
            goal_max = s.get("goal_max")
            if isinstance(goal_max, int) and goal_max > 0:
                search_done = int(goal_cur or 0)
                search_total = int(goal_max)
                search_count_mode = True
                search_reliable = True
                break
    elif search_total > 0:
        # 仪表盘「必应 / 搜索: 0/1 / 6」这类也是次数配额，不是旧版 30 分 PC 搜索条
        search_count_mode = True

    points_per_search = int(SEARCH_CONFIG.get("points_per_search") or 3)
    search_points_max = None if search_count_mode else (
        scraped.get("searchPoints") if search_reliable else None
    )
    if not isinstance(search_points_max, int):
        # count_mode 下用「次数」当积分单位，保证 ceil(points/3) 不会夸大
        search_points_max = max(0, search_total) * (1 if search_count_mode else points_per_search)
    search_points_cur = 0
    if search_total > 0:
        search_points_cur = int(round(search_points_max * (search_done / search_total)))

    activity_points_max = scraped.get("activityPoints") if isinstance(scraped.get("activityPoints"), int) else 0
    activity_points_cur = 0
    if activity_total > 0 and activity_points_max > 0:
        activity_points_cur = int(round(activity_points_max * (activity_done / activity_total)))

    # 面板「任务」：搜索 + 每日活动 + 首页每日任务 + 赚取页日常任务
    task_current = (
        max(0, search_done)
        + max(0, activity_done)
        + max(0, daily_set_done)
        + max(0, routine_done)
    )
    task_max = (
        max(0, search_total)
        + max(0, activity_total)
        + max(0, daily_set_total)
        + max(0, routine_total)
    )

    # 面板「积分」：优先今日积分；上限含可领取与各分区待领分
    today_points = scraped.get("todayPoints") if isinstance(scraped.get("todayPoints"), int) else None
    claimable = scraped.get("claimable") if isinstance(scraped.get("claimable"), int) else 0
    points_current = today_points if today_points is not None else (search_points_cur + activity_points_cur)
    points_max = max(
        points_current + max(0, claimable),
        search_points_max + activity_points_max + daily_set_points_pending + routine_points_pending,
        points_current + daily_set_points_pending + routine_points_pending,
        points_current,
    )

    # 兼容旧搜索逻辑（仍以搜索积分为主）
    pc_current = search_points_cur
    pc_max = search_points_max

    active_level = f"newLevel{level_num}" if level_num else level_name
    return {
        "dashboard": {
            "userStatus": {
                "availablePoints": balance,
                "isRewardsUser": True,
                "levelInfo": {
                    "activeLevel": active_level,
                    "activeLevelName": level_name,
                    "level": level_num,
                },
                "counters": {
                    "pcSearch": [
                        {
                            "pointProgress": pc_current,
                            "pointProgressMax": pc_max,
                            "pointMax": pc_max,
                        }
                    ],
                    "mobileSearch": [],
                },
            }
        },
        "isRewardsUser": True,
        "_source": "page_scrape",
        "_page": {
            "title": scraped.get("title"),
            "url": scraped.get("url") or last_url,
        },
        "_progress": _build_scrape_progress(
            search_done=search_done,
            search_total=search_total,
            search_count_mode=search_count_mode,
            search_reliable=search_reliable,
            activity_done=activity_done,
            activity_total=activity_total,
            daily_set_done=daily_set_done,
            daily_set_total=daily_set_total,
            routine_done=routine_done,
            routine_total=routine_total,
            today_points=today_points,
            claimable=claimable,
            task_current=task_current,
            task_max=task_max,
            points_current=points_current,
            points_max=points_max,
            earn_streaks=earn_streaks,
            earn_stamps=earn_stamps,
        ),
    }


def _build_scrape_progress(**kw) -> dict:
    """构造 _progress；连续打卡/印章抓取失败时省略字段，让面板沿用上一帧。"""
    progress = {
        "search_done": kw["search_done"],
        "search_total": kw["search_total"],
        "search_count_mode": bool(kw.get("search_count_mode")),
        "search_reliable": bool(kw.get("search_reliable")),
        "activity_done": kw["activity_done"],
        "activity_total": kw["activity_total"],
        "daily_set_done": kw["daily_set_done"],
        "daily_set_total": kw["daily_set_total"],
        "routine_done": kw["routine_done"],
        "routine_total": kw["routine_total"],
        "today_points": kw["today_points"],
        "claimable": kw["claimable"],
        "task_current": kw["task_current"],
        "task_max": kw["task_max"],
        "points_current": kw["points_current"],
        "points_max": kw["points_max"],
    }
    streaks = _normalize_streaks(kw.get("earn_streaks"))
    if streaks:
        progress["streaks"] = streaks
    stamps = _normalize_stamps(kw.get("earn_stamps"))
    if stamps.get("current") is not None or stamps.get("total") is not None:
        progress["stamps"] = stamps
    return progress


def _sum_counter_points(counter_items):
    current = 0
    maximum = 0
    if not counter_items:
        return 0, 0
    for item in counter_items:
        # JS: pointProgress / pointMax 或 pointProgressMax
        current += int(item.get("pointProgress") or 0)
        maximum += int(item.get("pointMax") or item.get("pointProgressMax") or 0)
    return current, maximum


def compute_remaining_searches(userinfo: dict, device_type: str) -> dict:
    """根据 Rewards counters 计算当前设备类型剩余搜索次数。

    device_type: "windows" (PC) 或 "iphone" (Mobile)
    """
    dashboard = userinfo.get("dashboard") or userinfo
    user_status = (dashboard or {}).get("userStatus") or {}
    counters = user_status.get("counters") or {}
    progress = userinfo.get("_progress") if isinstance(userinfo, dict) else None
    if not isinstance(progress, dict):
        progress = {}

    pc_current, pc_max = _sum_counter_points(counters.get("pcSearch") or [])
    mobile_current, mobile_max = _sum_counter_points(counters.get("mobileSearch") or [])

    if device_type == "windows":
        current_points = pc_current
        max_points = pc_max
        device_label = "电脑"
    else:
        current_points = mobile_current
        max_points = mobile_max
        device_label = "手机"

    # 页面抓取只有「次数」配额（例如连续打卡当日 0/1）时，直接按次数算，
    # 不要再除以 points_per_search=3，否则 1 次会被算成 2 次且永远降不下去。
    if progress.get("search_count_mode") and device_type == "windows":
        done = int(progress.get("search_done") or 0)
        total = int(progress.get("search_total") or 0)
        remaining_searches = max(0, total - done)
        return {
            "device_label": device_label,
            "pc": {"current": done, "max": total},
            "mobile": {"current": mobile_current, "max": mobile_max},
            "current_points": done,
            "max_points": total,
            "remaining_points": remaining_searches,
            "remaining_searches": int(remaining_searches),
            "total_searches": int(total),
            "count_mode": True,
        }

    # 若 counters 完全为空（无法获取数据），就用一个保守的兜底值
    # 但如果 counters 存在但 max_points 为 0，说明该设备不需要做任务，保持为 0
    if max_points <= 0 and not counters:
        max_points = 90

    remaining_points = max(0, max_points - current_points)
    points_per_search = SEARCH_CONFIG["points_per_search"]
    remaining_searches = (remaining_points + points_per_search - 1) // points_per_search if max_points > 0 else 0
    total_searches = (max_points + points_per_search - 1) // points_per_search if max_points > 0 else 0

    return {
        "device_label": device_label,
        "pc": {"current": pc_current, "max": pc_max},
        "mobile": {"current": mobile_current, "max": mobile_max},
        "current_points": current_points,
        "max_points": max_points,
        "remaining_points": remaining_points,
        "remaining_searches": int(remaining_searches),
        "total_searches": int(total_searches),
    }


def _clear_console() -> None:
    """清空控制台输出（在 Windows Terminal/PowerShell 下尽量兼容）。"""
    if not sys.stdout.isatty():
        return

    # 优先 ANSI（Windows Terminal/新 PowerShell 支持）
    try:
        sys.stdout.write("\x1b[2J\x1b[H")
        sys.stdout.flush()
        return
    except Exception:
        pass

    # 兜底：cls
    try:
        os.system("cls")
    except Exception:
        pass


def _supports_ansi() -> bool:
    """判断当前控制台是否大概率支持 ANSI 光标控制。"""
    if not sys.stdout.isatty():
        return False
    # Windows Terminal / VS Code terminal / 新版 PowerShell 通常支持
    # 这里不做过度检测，失败时会 fallback 到 clear。
    return True


def _bar(pct: float, width: int = 20) -> str:
    pct = max(0.0, min(100.0, pct))
    filled = int(round(width * (pct / 100.0)))
    return "[" + ("#" * filled) + ("-" * (width - filled)) + "]"


def _pct(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        # 当分母为0时，如果分子也为0，表示任务不需要做，返回100%
        return 100.0 if numerator <= 0 else 0.0
    return max(0.0, min(100.0, (numerator / denominator) * 100.0))


def _fmt_duration(seconds: float) -> str:
    """格式化运行时长为易读字符串"""
    seconds = int(max(0, seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _format_console_dashboard(
    *,
    userinfo: dict | None,
    stats: dict | None,
    status_text: str,
    search_index: int | None,
    search_total: int | None,
) -> str:
    now_str = time.strftime("%H:%M:%S")
    runtime_str = _fmt_duration(time.time() - APP_START_TS)

    def _search_progress(current: int, maximum: int) -> tuple[int, int]:
        points_per_search = SEARCH_CONFIG["points_per_search"]
        maximum = max(0, int(maximum))
        current = max(0, int(current))
        total = (maximum + points_per_search - 1) // points_per_search if points_per_search > 0 else 0
        remaining = max(0, maximum - current)
        remaining_searches = (remaining + points_per_search - 1) // points_per_search if points_per_search > 0 else 0
        done = max(0, total - remaining_searches)
        return done, total

    if userinfo is None or stats is None:
        lines = [
            f"当前时间:{now_str}  运行时长: {runtime_str}",
            "=" * 60,
            f"状态: {status_text}",
            "=" * 60,
        ]
        return "\n".join(lines)

    dashboard = userinfo.get("dashboard") or userinfo
    user_status = (dashboard or {}).get("userStatus") or {}
    level_info = user_status.get("levelInfo") or {}
    level_name = level_info.get("activeLevel") or level_info.get("level") or "未知"
    total_points = int(user_status.get("availablePoints") or 0)

    pc_cur = stats["pc"]["current"]
    pc_max = stats["pc"]["max"]

    pc_pct = _pct(pc_cur, pc_max)
    pc_done, pc_total = _search_progress(pc_cur, pc_max)

    def _status_line(done: int, total: int) -> str:
        # 统一展示为“状态: 剩余 N 次”，不显示 (进度) 或其它文案
        remaining_count = max(0, int(total) - int(done))
        return f"状态: 剩余 {remaining_count} 次"

    lines = [
        f"当前时间:{now_str}  运行时长: {runtime_str}",
        "=" * 60,
        f"等级: {level_name}",
        f"总积分: {total_points}",
        f"今日获取: {pc_cur} / {pc_max}  {_bar(pc_pct)} {pc_pct:6.1f}%",
        _status_line(pc_done, pc_total),
        "=" * 60,
    ]
    return "\n".join(lines)


def _render_console_dashboard(text: str, *, use_ansi: bool, first_paint: bool) -> None:
    """把仪表盘文本渲染到控制台（原地更新）。"""
    if not sys.stdout.isatty():
        print(text, end="")
        return

    if use_ansi:
        # 首次输出前清屏一次，后续用“回到左上角 + 清到屏末”实现无闪烁刷新
        if first_paint:
            sys.stdout.write("\x1b[2J\x1b[H")
        else:
            sys.stdout.write("\x1b[H\x1b[J")
        sys.stdout.write(text)
        sys.stdout.flush()
        return

    # fallback：不支持 ANSI 时就用清屏（可能闪一下）
    _clear_console()
    print(text, end="")


async def console_dashboard_refresh_loop(context, device_type: str, state: dict):
    """定时刷新 Rewards 数据，供控制台仪表盘显示。

    使用独立 context，避免与主任务页的关页逻辑冲突。
    """
    while True:
        probe_ctx = None
        try:
            browser = getattr(context, "browser", None)
            if browser is None or not browser.is_connected():
                state["error"] = "browser closed"
                break
            probe_ctx = await browser.new_context(
                storage_state=await context.storage_state()
            )
            userinfo = await fetch_rewards_userinfo(probe_ctx, timeout_ms=20000)
            stats = compute_remaining_searches(userinfo, device_type)
            state["userinfo"] = userinfo
            state["stats"] = stats
            state["error"] = None
            state["last_fetch_ts"] = time.time()
        except Exception as e:
            state["error"] = str(e)
        finally:
            if probe_ctx is not None:
                try:
                    await probe_ctx.close()
                except Exception:
                    pass

        await asyncio.sleep(DASHBOARD_REFRESH_SECONDS)


async def run_rewards_auto_search(page, context, device_type: str):
    """自动完成 Bing 搜索任务（等价于 userscript 的 startSearchTask）。"""
    from activities import claim_available_rewards, complete_daily_activities

    # 控制台仪表盘：启动后台刷新
    state = {"userinfo": None, "stats": None, "error": None}
    refresh_task = asyncio.create_task(console_dashboard_refresh_loop(context, device_type, state))

    status_text = "准备..."
    use_ansi = _supports_ansi()
    first_paint = True
    print("\n正在获取 Rewards 搜索进度...")
    try:
        userinfo = await fetch_rewards_userinfo(context, page=page)
        stats = compute_remaining_searches(userinfo, device_type)
        state["userinfo"] = userinfo
        state["stats"] = stats
    except Exception as e:
        state["error"] = str(e)
        userinfo = None
        stats = None

    # 先领取 + 每日活动（即使搜索已完成也执行）
    try:
        await claim_available_rewards(page, context=context, log=lambda m: print(m))
    except Exception as e:
        print(f"自动领取失败: {e}")
    try:
        page, _ = await complete_daily_activities(page, context, log=lambda m: print(m))
    except Exception as e:
        print(f"每日活动失败: {e}")
        try:
            pages = [p for p in context.pages if not p.is_closed()]
            if pages:
                page = pages[-1]
        except Exception:
            pass

    _render_console_dashboard(
        _format_console_dashboard(
            userinfo=state.get("userinfo"),
            stats=state.get("stats"),
            status_text=status_text if not state.get("error") else f"错误: {state['error']}",
            search_index=None,
            search_total=None,
        ),
        use_ansi=use_ansi,
        first_paint=first_paint,
    )
    first_paint = False

    if stats is None:
        refresh_task.cancel()
        try:
            await refresh_task
        except Exception:
            pass
        raise RuntimeError(f"无法获取 Rewards 数据: {state.get('error')}")

    remaining = stats["remaining_searches"]
    total = stats["total_searches"]
    # 用控制台仪表盘展示（不再额外 print 一行）

    # 检查当前设备是否需要执行任务
    if total <= 0 or remaining <= 0:
        status_text = "剩余 0 次"
        _render_console_dashboard(
            _format_console_dashboard(
                userinfo=state.get("userinfo"),
                stats=state.get("stats"),
                status_text=status_text,
                search_index=None,
                search_total=None,
            ),
            use_ansi=use_ansi,
            first_paint=first_paint,
        )
        refresh_task.cancel()
        try:
            await refresh_task
        except Exception:
            pass
        return

    if stats["max_points"] <= 0:
        status_text = "剩余 0 次"
        _render_console_dashboard(
            _format_console_dashboard(
                userinfo=state.get("userinfo"),
                stats=state.get("stats"),
                status_text=status_text,
                search_index=None,
                search_total=None,
            ),
            use_ansi=use_ansi,
            first_paint=first_paint,
        )
        refresh_task.cancel()
        try:
            await refresh_task
        except Exception:
            pass
        return

    delay_cfg = SEARCH_CONFIG["pc"] if device_type == "windows" else SEARCH_CONFIG["mobile"]
    min_ms = delay_cfg["min_delay_ms"]
    max_ms = delay_cfg["max_delay_ms"]

    # 先确保能打开 Bing（有时直接搜索 URL 会被重定向）
    if page.url == "about:blank":
        await page.goto("https://www.bing.com", wait_until=DOMCONTENTLOADED)

    status_text = "开始自动搜索（Ctrl+C 可中断）"
    _render_console_dashboard(
        _format_console_dashboard(
            userinfo=state.get("userinfo"),
            stats=state.get("stats"),
            status_text=status_text,
            search_index=None,
            search_total=None,
        ),
        use_ansi=use_ansi,
        first_paint=first_paint,
    )

    # 对齐 userscript：首次延迟 2 秒再开始（避免一打开就“秒搜”）
    await asyncio.sleep(2)

    for i in range(1, remaining + 1):
        query = generate_random_query()

        try:
            status_text = f"搜索中... 关键词: {query}"
            _render_console_dashboard(
                _format_console_dashboard(
                    userinfo=state.get("userinfo"),
                    stats=state.get("stats"),
                    status_text=status_text if not state.get("error") else f"{status_text} | 错误: {state['error']}",
                    search_index=None,
                    search_total=None,
                ),
                use_ansi=use_ansi,
                first_paint=first_paint,
            )

            # 更像 userscript：在搜索框里输入并提交（失败才 fallback 到 goto 搜索 URL）
            ok = False
            search_coro = _perform_bing_search_like_human(page, query)
            try:
                # 内部各步已各自超时；这里只做兜底，不要设太紧，否则会打断正常慢加载
                ok = await asyncio.wait_for(search_coro, timeout=75)
            except asyncio.TimeoutError:
                status_text = "搜索超时，刷新页面重试"
                _render_console_dashboard(
                    _format_console_dashboard(
                        userinfo=state.get("userinfo"),
                        stats=state.get("stats"),
                        status_text=status_text,
                        search_index=None,
                        search_total=None,
                    ),
                    use_ansi=use_ansi,
                    first_paint=first_paint,
                )
                try:
                    await page.goto("https://www.bing.com", wait_until="commit", timeout=20000)
                except Exception:
                    pass
                ok = False
            except Exception:
                ok = False

            if not ok:
                await _goto_bing_search(page, query)

            # 轻量随机交互：滚动/偶尔点开一个结果再返回
            await _maybe_human_scroll(page)
            await _maybe_click_one_result(page)
        except Exception as e:
            # 网络波动/跳转异常时，尝试回到首页再继续
            status_text = f"搜索跳转失败: {e}"
            _render_console_dashboard(
                _format_console_dashboard(
                    userinfo=state.get("userinfo"),
                    stats=state.get("stats"),
                    status_text=status_text,
                        search_index=None,
                        search_total=None,
                ),
                use_ansi=use_ansi,
                first_paint=first_paint,
            )
            try:
                await page.goto("https://www.bing.com", wait_until="commit", timeout=20000)
            except Exception:
                pass

        # 用 monotonic 做倒计时：更稳定（系统时间调整/睡眠恢复时不容易“看起来卡住”）
        delay_ms = random.randint(min_ms, max_ms)
        end_ts = time.monotonic() + (delay_ms / 1000.0)
        while True:
            remaining_seconds = int((end_ts - time.monotonic()) + 0.999)
            if remaining_seconds <= 0:
                break

            status_text = f"等待 {remaining_seconds} 秒"
            _render_console_dashboard(
                _format_console_dashboard(
                    userinfo=state.get("userinfo"),
                    stats=state.get("stats"),
                    status_text=status_text if not state.get("error") else f"{status_text} | 错误: {state['error']}",
                    search_index=None,
                    search_total=None,
                ),
                use_ansi=use_ansi,
                first_paint=first_paint,
            )

            # 让 UI 每秒刷新；末尾阶段用更短 sleep 以更平滑
            await asyncio.sleep(min(1.0, max(0.1, end_ts - time.monotonic())))

    status_text = "剩余 0 次"
    _render_console_dashboard(
        _format_console_dashboard(
            userinfo=state.get("userinfo"),
            stats=state.get("stats"),
            status_text=status_text,
            search_index=None,
            search_total=None,
        ),
        use_ansi=use_ansi,
        first_paint=first_paint,
    )

    # 可选：结束后再拉一次数据，展示最新进度（失败也不影响主流程）
    try:
        userinfo2 = await fetch_rewards_userinfo(context)
        stats2 = compute_remaining_searches(userinfo2, device_type)
        state["userinfo"] = userinfo2
        state["stats"] = stats2

        # 验证伪装是否成功：如果是 iPhone 模式，检查是否在"移动搜索"计数上增加了
        if device_type == "iphone":
            before_mobile = stats["mobile"]["current"]
            after_mobile = stats2["mobile"]["current"]
            if after_mobile > before_mobile:
                spoof_result = f"✓ 手机伪装成功（移动搜索：{before_mobile} → {after_mobile}）"
            else:
                spoof_result = f"✗ 伪装可能失败（移动搜索未增加：{before_mobile} / {stats2['mobile']['max']}）"
        else:
            spoof_result = ""

        _render_console_dashboard(
            _format_console_dashboard(
                userinfo=state.get("userinfo"),
                stats=state.get("stats"),
                status_text=f"剩余 0 次",
                search_index=None,
                search_total=None,
            ),
            use_ansi=use_ansi,
            first_paint=first_paint,
        )
    except Exception as e:
        # 只在控制台提示，不抛出
        _render_console_dashboard(
            _format_console_dashboard(
                userinfo=state.get("userinfo"),
                stats=state.get("stats"),
                status_text=f"剩余 0 次",
                search_index=None,
                search_total=None,
            ),
            use_ansi=use_ansi,
            first_paint=first_paint,
        )

    # 结束后台刷新
    refresh_task.cancel()
    try:
        await refresh_task
    except Exception:
        pass


def get_cookie_files():
    """获取所有已保存的cookie文件"""
    # 优先从可写目录读取（exe 同目录），其次从打包资源目录读取（onefile 临时解压）
    exe_cookies_dir = _get_exe_dir() / "Assets" / "cookies"
    bundle_cookies_dir = _get_bundle_dir() / "Assets" / "cookies"

    cookie_files: list[Path] = []
    seen: set[Path] = set()
    for d in [exe_cookies_dir, bundle_cookies_dir]:
        try:
            if d.exists():
                for p in d.glob("*.json"):
                    rp = p.resolve()
                    if rp not in seen:
                        seen.add(rp)
                        cookie_files.append(p)
        except Exception:
            # 目录不可访问就跳过
            continue

    return cookie_files


def select_cookie_file():
    """让用户选择cookie文件"""
    cookie_files = get_cookie_files()

    # 去重：同名账号优先选择 exe 同目录下的（可写、可更新）
    by_name: dict[str, Path] = {}
    exe_dir = _get_exe_dir().resolve()
    for p in cookie_files:
        name = p.stem
        if name not in by_name:
            by_name[name] = p
            continue
        try:
            # 若当前是 exe 同目录，覆盖掉 bundle 中的同名文件
            if p.resolve().is_relative_to(exe_dir):
                by_name[name] = p
        except Exception:
            # Python < 3.9 或路径解析失败时，保持现状
            pass

    cookie_files = sorted(by_name.values(), key=lambda x: x.stem.lower())
    
    if not cookie_files:
        print("\n未找到已保存的cookie文件!")
        return None
    
    print("\n可用的账号:")
    for i, file in enumerate(cookie_files, 1):
        account_name = file.stem  # 获取不带扩展名的文件名
        print(f"{i}. {account_name}")
    
    while True:
        try:
            choice = input("\n请选择账号 (输入序号): ").strip()
            index = int(choice) - 1
            if 0 <= index < len(cookie_files):
                return cookie_files[index]
            else:
                print("无效的选择，请重新输入!")
        except ValueError:
            print("请输入有效的数字!")
        except KeyboardInterrupt:
            return None




async def login_and_save():
    """登录并保存cookie"""
    # 注意：onefile 打包下 __file__ 在临时目录，写入会丢失；所以固定写到 exe 同目录。
    cookies_dir = _get_exe_dir() / "Assets" / "cookies"
    cookies_dir.mkdir(parents=True, exist_ok=True)
    
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            channel=BROWSER_CHANNEL,
            headless=False
        )
        
        context = await browser.new_context()
        page = await context.new_page()
        
        try:
            print("正在打开 Bing Rewards 页面...")
            await page.goto(
                "https://rewards.bing.com/?ref=rewardspanel",
                wait_until=DOMCONTENTLOADED,
                timeout=60000,
            )
            
            print("\n请在浏览器中登录您的Microsoft账户...")
            print("登录完成后，按回车键保存Cookie...")
            
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, input)
            
            # 获取账户名
            account_name = None
            
            try:
                account_xpath = '//*[@id="mectrl_currentAccount_secondary"]'
                account_element = await page.query_selector(f"xpath={account_xpath}")
                if account_element:
                    text = await account_element.text_content()
                    if text and text.strip():
                        account_name = text.strip()
                        print(f"\n检测到账户: {account_name}")
            except Exception as e:
                print(f"方法1失败: {e}")
            
            if not account_name:
                try:
                    account_element = await page.query_selector("#mectrl_currentAccount_secondary")
                    if account_element:
                        text = await account_element.text_content()
                        if text and text.strip():
                            account_name = text.strip()
                            print(f"\n检测到账户: {account_name}")
                except Exception as e:
                    print(f"方法2失败: {e}")
            
            if not account_name:
                try:
                    account_name = await page.evaluate('''() => {
                        const el = document.getElementById("mectrl_currentAccount_secondary");
                        return el ? el.textContent.trim() : null;
                    }''')
                    if account_name:
                        print(f"\n检测到账户: {account_name}")
                except Exception as e:
                    print(f"方法3失败: {e}")
            
            if not account_name:
                account_name = "未知账户"
                print("\n警告: 未能检测到账户名，使用默认名称")

            # 保存前确认 Rewards API/页面抓取可用，避免写入半成品会话
            try:
                await fetch_rewards_userinfo(context, timeout_ms=20000, page=page)
            except Exception as e:
                print(f"\n错误: Rewards API 不可用，未保存会话: {e}")
                return

            account = await resolve_account_identity(page, context, cookies_dir=cookies_dir)
            cookie_file, removed = await save_account_session(context, cookies_dir, account)
            print(f"会话已保存到: {cookie_file}")
            if removed:
                print("已删除同账号重复文件:", ", ".join(p.name for p in removed))
            await asyncio.sleep(1)
            
        except Exception as e:
            print(f"\n错误: {str(e)}")
        finally:
            try:
                await browser.close()
            except Exception as e:
                print(f"关闭浏览器时出现异常（可忽略）: {e}")
            print("浏览器已关闭")


async def use_saved_cookie():
    """使用已保存的cookie访问Bing"""
    # 选择cookie文件
    cookie_file = select_cookie_file()
    if not cookie_file:
        print("\n操作已取消")
        return
    
    # 加载会话（兼容旧 cookie 数组与 storage_state）
    try:
        storage_state = load_auth_state(cookie_file)
    except Exception as e:
        print(f"\n读取会话失败: {e}")
        return
    
    device_type = "windows"
    user_agent = USER_AGENTS[device_type]
    
    print(f"\n已选择账号: {cookie_file.stem}")
    print(f"设备类型: Windows")
    print(f"User-Agent: {user_agent}")
    
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            channel=BROWSER_CHANNEL,
            headless=False
        )
        
        # 创建上下文时设置 user agent
        # 说明：在 Windows 上用 Chromium(Edge) 不能“真正变成 iOS Safari/WebKit”，但可以：
        # - 让站点看到 iPhone UA
        # - 同时启用 is_mobile/has_touch/device_scale_factor 等移动特征
        # 这比只改 UA 更一致。

        if device_type == "windows":
            context_kwargs = {
                "user_agent": user_agent,
                "viewport": {"width": 1920, "height": 1080},
                "screen": {"width": 1920, "height": 1080},
                # 可选：更贴近中文用户环境（不影响 cookie 身份）
                "locale": "zh-CN",
            }
        else:
            # 优先使用 Playwright 内置设备配置（能一次性带上 viewport/is_mobile/has_touch 等）
            # 设备名会随 Playwright 版本略有差异，所以做 KeyError 兜底。
            device_profile = None
            for name in ["iPhone 15", "iPhone 14", "iPhone 13", "iPhone 12"]:
                try:
                    device_profile = p.devices[name]
                    break
                except Exception:
                    continue

            context_kwargs = dict(device_profile or {})
            # 保持你自定义的 iPhone UA（更贴近你设定的版本），覆盖 profile 默认 UA
            context_kwargs["user_agent"] = user_agent

            # 视口与屏幕（screen 不一定必须，但有助于减少“桌面窗口”味道）
            context_kwargs.setdefault("viewport", {"width": 390, "height": 844})
            context_kwargs.setdefault("screen", {"width": 390, "height": 844})

            # 显式打开移动特征
            context_kwargs["is_mobile"] = True
            context_kwargs["has_touch"] = True
            context_kwargs["device_scale_factor"] = 3

            # 移动端本地化设置
            context_kwargs["locale"] = "zh-CN"
            context_kwargs["timezone_id"] = "Asia/Shanghai"

        context_kwargs["storage_state"] = storage_state
        context = await browser.new_context(**context_kwargs)
        
        page = await context.new_page()
        
        try:
            print("\n正在打开 Bing 页面...")
            await page.goto("https://www.bing.com", wait_until=DOMCONTENTLOADED)

            # 选择 UA 后自动开始（移植自 Microsoft Rewards Dashboard.js）
            await run_rewards_auto_search(page, context, device_type)

            print("\n脚本执行结束，按回车键关闭浏览器...")
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, input)
            
        except Exception as e:
            print(f"\n错误: {str(e)}")
        finally:
            try:
                await browser.close()
            except Exception as e:
                print(f"关闭浏览器时出现异常（可忽略）: {e}")
            print("浏览器已关闭")


async def main():
    """主函数"""
    print("\n请选择操作:")
    print("1. 登录并保存Cookie")
    print("2. 使用并开始每日任务")
    
    while True:
        try:
            choice = input("\n请选择操作 (输入序号): ").strip()
            if choice == "1":
                await login_and_save()
                break
            elif choice == "2":
                await use_saved_cookie()
                break
            else:
                print("无效的选择，请重新输入!")
        except KeyboardInterrupt:
            print("\n\n操作已取消")
            break


if __name__ == "__main__":
    print("=" * 60)
    print("My QQ 3183670554")
    print("=" * 60)
    asyncio.run(main())
