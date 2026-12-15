#!/usr/bin/env python3
"""
南京工业大学教务处（教学评估中心）公告通知每日监控与早报汇总脚本
- 零第三方依赖（仅使用 Python 3 标准库）
- 支持 GitHub Actions 定时运行、Gemini API 结构化总结、Bark iOS 推送
- 输出 output/latest.json 供 iPhone 快捷指令自动同步至苹果「提醒事项」
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

BJT = datetime.timezone(datetime.timedelta(hours=8))
LIST_URL = "https://jwc.njtech.edu.cn/index/ggtz.htm"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_DIR = BASE_DIR / "output"
SEEN_FILE = DATA_DIR / "seen_notices.json"
CALENDAR_EVENTS_FILE = DATA_DIR / "calendar_events.json"
LATEST_FILE = OUTPUT_DIR / "latest.json"
ICS_FILE = OUTPUT_DIR / "jwc.ics"

MAX_SEEN_IDS = 300
MAX_CALENDAR_EVENTS = 50
INITIAL_LOOKBACK_DAYS = 14
MAX_CANDIDATES_PER_RUN = 12
MAX_CONTENT_CHARS = 1200

TEACHER_OR_NOISE_KEYWORDS = (
    "违规情况通报",
    "青年教师",
    "教师教学",
    "教师自我评价",
    "同行评价",
    "教学管理服务奖",
    "教师培训",
    "赋能高校教师",
    "授课竞赛",
    "教研教改",
    "教学督导",
)

UNDERGRAD_ACTION_KEYWORDS = (
    "学生评教",
    "评教",
    "重修",
    "补修",
    "收费",
    "缴费",
    "选课",
    "四、六级",
    "四六级",
    "英语",
    "考试",
    "转专业",
    "实习",
    "实训",
    "推免",
    "毕业设计",
    "毕业论文",
    "补考",
    "缓考",
    "学籍",
    "辅修",
    "微专业",
    "助学",
    "报名",
    "申报",
)

ATTACHMENT_EXTS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".ppt", ".pptx")


def now_bjt() -> datetime.datetime:
    return datetime.datetime.now(BJT)


def decode_html_bytes(raw: bytes) -> str:
    for enc in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def make_notice_id(url: str) -> str:
    m_info = re.search(r"/info/(\d+)/(\d+)\.htm", url)
    if m_info:
        return f"info-{m_info.group(1)}-{m_info.group(2)}"
    m_wb = re.search(r"[?&]wbnewsid=(\d+)", url)
    if m_wb:
        return f"wbnews-{m_wb.group(1)}"
    digest = hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
    return f"url-{digest}"


class ListHTMLParser(HTMLParser):
    """解析 VSB9 教务处公告列表页中的 <ul class="my-list">。"""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.in_my_list = False
        self.ul_depth = 0
        self.in_li = False
        self.in_a = False
        self.in_date_span = False
        self.current_href = ""
        self.current_title_attr = ""
        self.current_a_parts: list[str] = []
        self.current_date_parts: list[str] = []
        self.current_li_parts: list[str] = []
        self.notices: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tag_l = tag.lower()

        if tag_l == "ul":
            classes = attr_map.get("class", "").split()
            if not self.in_my_list and "my-list" in classes:
                self.in_my_list = True
                self.ul_depth = 1
                return
            if self.in_my_list:
                self.ul_depth += 1
                return

        if not self.in_my_list:
            return

        if tag_l == "li" and self.ul_depth == 1:
            self.in_li = True
            self.in_a = False
            self.in_date_span = False
            self.current_href = ""
            self.current_title_attr = ""
            self.current_a_parts = []
            self.current_date_parts = []
            self.current_li_parts = []
        elif self.in_li and tag_l == "a" and not self.current_href:
            self.in_a = True
            self.current_href = attr_map.get("href", "").strip()
            self.current_title_attr = attr_map.get("title", "").strip()
        elif self.in_li and tag_l == "span":
            classes = attr_map.get("class", "").split()
            if "date" in classes:
                self.in_date_span = True

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if not self.in_my_list:
            return

        if tag_l == "ul":
            self.ul_depth -= 1
            if self.ul_depth <= 0:
                self.in_my_list = False
                self.ul_depth = 0
        elif tag_l == "a" and self.in_a:
            self.in_a = False
        elif tag_l == "span" and self.in_date_span:
            self.in_date_span = False
        elif tag_l == "li" and self.in_li and self.ul_depth == 1:
            self.in_li = False
            title = normalize_space("".join(self.current_a_parts)) or normalize_space(
                self.current_title_attr
            )
            date_text = normalize_space("".join(self.current_date_parts))
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_text):
                m = re.search(r"\d{4}-\d{2}-\d{2}", "".join(self.current_li_parts))
                date_text = m.group(0) if m else ""
            if self.current_href and title:
                full_url = urllib.parse.urljoin(self.base_url, self.current_href)
                self.notices.append(
                    {
                        "id": make_notice_id(full_url),
                        "title": title,
                        "date": date_text,
                        "url": full_url,
                    }
                )

    def handle_data(self, data: str) -> None:
        if not self.in_li:
            return
        self.current_li_parts.append(data)
        if self.in_a:
            self.current_a_parts.append(data)
        if self.in_date_span:
            self.current_date_parts.append(data)


def parse_list_html(html_text: str, base_url: str = LIST_URL) -> list[dict[str, str]]:
    parser = ListHTMLParser(base_url=base_url)
    parser.feed(html_text)
    parser.close()
    return parser.notices


class DetailHTMLParser(HTMLParser):
    """解析 VSB9 通知详情页正文与附件链接。"""

    BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section"}
    SKIP_TAGS = {"script", "style", "noscript"}

    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.skip_depth = 0
        self.article_depth = 0
        self.main_right_depth = 0
        self.article_parts: list[str] = []
        self.main_right_parts: list[str] = []
        self.in_a = False
        self.current_a_href = ""
        self.current_a_parts: list[str] = []
        self.attachments: list[dict[str, str]] = []
        self._seen_attach_urls: set[str] = set()

    def _is_article_container(self, attr_map: dict[str, str]) -> bool:
        elem_id = attr_map.get("id", "").lower()
        classes = set(attr_map.get("class", "").lower().split())
        if elem_id.startswith("vsb_content"):
            return True
        if classes & {"v_news_content", "single-content", "article-content"}:
            return True
        return False

    def _is_main_right(self, attr_map: dict[str, str]) -> bool:
        classes = set(attr_map.get("class", "").split())
        return "mainRight" in classes

    def _append_text(self, text: str) -> None:
        if self.article_depth > 0:
            self.article_parts.append(text)
        if self.main_right_depth > 0:
            self.main_right_parts.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag_l in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return

        if self.article_depth > 0:
            self.article_depth += 1
        elif self._is_article_container(attr_map):
            self.article_depth = 1

        if self.main_right_depth > 0:
            self.main_right_depth += 1
        elif self._is_main_right(attr_map):
            self.main_right_depth = 1

        if tag_l in self.BLOCK_TAGS:
            self._append_text("\n")

        if tag_l == "a" and (self.article_depth > 0 or self.main_right_depth > 0):
            href = attr_map.get("href", "").strip()
            if href:
                self.in_a = True
                self.current_a_href = href
                self.current_a_parts = []

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in self.SKIP_TAGS and self.skip_depth > 0:
            self.skip_depth -= 1
            return
        if self.skip_depth > 0:
            return

        if tag_l == "a" and self.in_a:
            href_l = self.current_a_href.lower()
            is_attach = ("download.jsp" in href_l) or any(
                href_l.split("?", 1)[0].endswith(ext) for ext in ATTACHMENT_EXTS
            )
            if is_attach:
                abs_url = urllib.parse.urljoin(self.page_url, self.current_a_href)
                if abs_url not in self._seen_attach_urls:
                    self._seen_attach_urls.add(abs_url)
                    name = normalize_space("".join(self.current_a_parts)) or "附件"
                    self.attachments.append({"name": name, "url": abs_url})
            self.in_a = False
            self.current_a_href = ""
            self.current_a_parts = []

        if tag_l in self.BLOCK_TAGS:
            self._append_text("\n")

        if self.article_depth > 0:
            self.article_depth -= 1
        if self.main_right_depth > 0:
            self.main_right_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        if self.in_a:
            self.current_a_parts.append(data)
        self._append_text(data)

    def get_clean_text(self) -> str:
        raw = "".join(self.article_parts).strip()
        if len(raw) < 20:
            raw = "".join(self.main_right_parts).strip()
        lines = [normalize_space(line) for line in raw.splitlines()]
        lines = [line for line in lines if line]
        text = "\n".join(lines)
        if len(text) > MAX_CONTENT_CHARS:
            text = text[:MAX_CONTENT_CHARS] + "…（正文已截断）"
        return text


def http_get_text(url: str, timeout: int = 15) -> tuple[str, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        raw = resp.read()
    return decode_html_bytes(raw), final_url


def fetch_detail(url: str, timeout: int = 15) -> dict[str, Any]:
    intranet_msg = "（该通知正文需校园网或统一身份认证登录查看，仅依据标题汇总）"
    try:
        html_text, final_url = http_get_text(url, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, OSError):
        return {"content": intranet_msg, "attachments": []}

    final_l = final_url.lower()
    if "u.njtech.edu.cn/cas" in final_l or "login" in final_l:
        return {"content": intranet_msg, "attachments": []}

    parser = DetailHTMLParser(page_url=final_url)
    parser.feed(html_text)
    parser.close()
    text = parser.get_clean_text()
    if not text:
        text = intranet_msg
    return {"content": text, "attachments": parser.attachments[:5]}


def load_seen_state() -> dict[str, Any]:
    if not SEEN_FILE.exists():
        return {"seen_ids": [], "updated_at": ""}
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("seen_ids"), list):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"seen_ids": [], "updated_at": ""}


def save_seen_state(seen_ids: list[str], updated_at: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # 保持顺序去重，保留最近 MAX_SEEN_IDS 条
    deduped = list(dict.fromkeys(seen_ids))[:MAX_SEEN_IDS]
    payload = {"seen_ids": deduped, "updated_at": updated_at}
    SEEN_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def select_candidate_notices(
    all_notices: list[dict[str, str]],
    seen_ids: list[str],
    today: datetime.date,
    force_digest: bool,
) -> tuple[list[dict[str, str]], bool]:
    """返回 (待分析通知列表, 是否为首次或强制汇总)。"""
    seen_set = set(seen_ids)
    is_initial_or_forced = force_digest or (len(seen_set) == 0)

    if is_initial_or_forced:
        cutoff = today - datetime.timedelta(days=INITIAL_LOOKBACK_DAYS)
        recent: list[dict[str, str]] = []
        for item in all_notices:
            try:
                d = datetime.date.fromisoformat(item["date"])
            except ValueError:
                recent.append(item)
                continue
            if d >= cutoff:
                recent.append(item)
        if not recent:
            recent = all_notices[:5]
        return recent[:MAX_CANDIDATES_PER_RUN], True

    new_items = [item for item in all_notices if item["id"] not in seen_set]
    return new_items[:MAX_CANDIDATES_PER_RUN], False


def normalize_remind_at(value: str, today_str: str) -> str:
    """确保 remind_at 永远是合法的 YYYY-MM-DD HH:MM（杜绝 24:00 或空字符串）。"""
    text = (value or "").strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}):(\d{2})", text)
    if m:
        date_part, hh_str, mm_str = m.group(1), m.group(2), m.group(3)
        hh, mm = int(hh_str), int(mm_str)
        if hh == 24 and mm == 0:
            return f"{date_part} 20:00"
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            try:
                datetime.date.fromisoformat(date_part)
                return f"{date_part} {hh:02d}:{mm:02d}"
            except ValueError:
                pass
    m_date = re.match(r"^(\d{4}-\d{2}-\d{2})$", text)
    if m_date:
        try:
            datetime.date.fromisoformat(m_date.group(1))
            return f"{m_date.group(1)} 09:00"
        except ValueError:
            pass
    return f"{today_str} 10:00"


def sanitize_digest_payload(
    raw_obj: dict[str, Any], notices: list[dict[str, Any]], today_str: str
) -> dict[str, Any]:
    today_mmdd = today_str[5:]
    has_important = bool(raw_obj.get("has_important", False))
    push_title = str(raw_obj.get("push_title") or "").strip()
    if not push_title:
        push_title = f"南工大教务早报（{today_mmdd}）：{len(notices)}条新通知"
    push_body = str(raw_obj.get("push_body") or "").strip()
    if not push_body:
        push_body = "\n".join(f"- [{n['date']}] {n['title']}" for n in notices[:8])
    if len(push_body) > 950:
        push_body = push_body[:945] + "…"

    reminders_out: list[dict[str, str]] = []
    raw_reminders = raw_obj.get("reminders")
    if isinstance(raw_reminders, list):
        for idx, item in enumerate(raw_reminders[:5]):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            if not title.startswith("【教务】"):
                title = f"【教务】{title}"
            rid = str(item.get("id") or f"rem-{today_str}-{idx + 1}").strip()
            remind_at = normalize_remind_at(str(item.get("remind_at") or ""), today_str)
            deadline_text = str(item.get("deadline_text") or "详见通知").strip()
            notes = str(item.get("notes") or "").strip()
            reminders_out.append(
                {
                    "id": rid,
                    "title": title,
                    "remind_at": remind_at,
                    "deadline_text": deadline_text,
                    "notes": notes,
                }
            )

    return {
        "has_important": has_important or bool(reminders_out),
        "push_title": push_title,
        "push_body": push_body,
        "reminders": reminders_out,
    }


def extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        obj = json.loads(cleaned[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("Gemini 返回内容不是合法 JSON 对象")


def discover_studio_models(api_key: str) -> list[str]:
    """当内置模型名全部 404 时，动态查询 /v1beta/models 自动挑选可用的 Gemini Flash 模型。"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(api_key, safe='')}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        print(f"[WARN] 动态发现 Gemini 模型失败: {e}", file=sys.stderr)
        return []

    excluded = ("embedding", "imagen", "veo", "tts", "audio", "live", "robotics", "aqa")
    flash_models: list[str] = []
    other_models: list[str] = []
    for m in data.get("models") or []:
        if not isinstance(m, dict):
            continue
        methods = m.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = str(m.get("name") or "")
        if not name.startswith("models/gemini-"):
            continue
        short = name[len("models/") :]
        short_l = short.lower()
        if any(ex in short_l for ex in excluded):
            continue
        if "flash" in short_l:
            flash_models.append(short)
        else:
            other_models.append(short)

    flash_models.sort(reverse=True)
    other_models.sort(reverse=True)
    return (flash_models + other_models)[:3]


def summarize_with_gemini(
    notices: list[dict[str, Any]], today_str: str, api_key: str
) -> dict[str, Any]:
    primary_model = (
        os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    )
    studio_models = list(
        dict.fromkeys(
            [
                primary_model,
                "gemini-3.5-flash-lite",
                "gemini-3.5-flash",
                "gemini-3-flash-preview",
            ]
        )
    )

    studio_v1beta = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "{model}:generateContent?key={key}"
    )
    vertex_v1 = (
        "https://aiplatform.googleapis.com/v1/publishers/google/models/"
        "{model}:generateContent?key={key}"
    )

    endpoint_candidates: list[tuple[str, str, str]] = [
        ("studio-v1beta", studio_v1beta, m) for m in studio_models
    ]

    prompt = (
        f"你是南京工业大学在校本科生的教务早报助手。今天是北京时间 {today_str}。\n"
        "请阅读下方教务处公告列表（含正文和附件信息），帮我筛选并汇总：\n"
        "1. 重点提取与【普通在校本科生】有关的通知（选课、评教、重修/补修缴费、四六级及各类考试、转专业、实习实训、推免、毕业设计、缓考补考、奖助评优等）。\n"
        "2. 自动过滤纯教师向通知（教师授课竞赛、教师培训、教学管理服务奖、教师自评与同行评价等）以及常规考试违规情况通报，仅在 push_body 末尾用 1 行简略带过已略过的条数与类型。\n"
        "3. push_body 为手机推送纯文本（不使用 Markdown 粗体星号，不超过 800 字），清楚写明每条重要通知：\n"
        "   - 发生了什么\n"
        "   - 你可以做什么（含关键截止时间、办理入口/平台）\n"
        "4. reminders 数组仅放入本科生【真正可能需要去检查或操作】的事项（0 到 5 条），严禁把纯教师通知或考试违规通报放入 reminders。\n"
        "5. 每个 reminder 字段规范：\n"
        "   - id: 对应通知的 id\n"
        "   - title: 简短可执行标题，必须以「【教务】」开头\n"
        "   - remind_at: 必填，格式严格为 YYYY-MM-DD HH:MM（北京时间 24 小时制，绝对不能输出 24:00；"
        "若通知截止时间是某天 24:00，请设为当天 20:00 或提前一天 09:00；若通知未写明确截止日期，请设为 "
        f"{today_str} 10:00）\n"
        "   - deadline_text: 人类可读的截止时间，如「2026-12-15 24:00」或「详见通知」\n"
        "   - notes: 1-2 句操作指引 + 原文链接（如有附件一并提示）\n\n"
        "请严格输出如下 JSON 格式（不要输出任何额外解释）：\n"
        "{\n"
        '  "has_important": true,\n'
        f'  "push_title": "南工大教务早报（{today_str[5:]}）：X项本科生相关",\n'
        '  "push_body": "...",\n'
        '  "reminders": [\n'
        "    {\n"
        '      "id": "info-1161-7063",\n'
        '      "title": "【教务】完成本学期学生网上评教",\n'
        f'      "remind_at": "{today_str} 20:00",\n'
        '      "deadline_text": "2026-12-15 24:00",\n'
        '      "notes": "操作说明\\n原文：https://..."\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "以下是本次抓取的教务处公告数据：\n"
        + json.dumps(notices, ensure_ascii=False, indent=2)
    )

    body_bytes = json.dumps(
        {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")

    last_err: Exception | None = None
    tried_models: set[tuple[str, str]] = set()

    def _try_candidate(label: str, tmpl: str, model: str) -> dict[str, Any] | None:
        nonlocal last_err
        if (label, model) in tried_models:
            return None
        tried_models.add((label, model))
        endpoint = tmpl.format(
            model=urllib.parse.quote(model, safe=""),
            key=urllib.parse.quote(api_key, safe=""),
        )
        max_attempts = 3 if label == "studio-v1beta" else 1
        for attempt in range(1, max_attempts + 1):
            req = urllib.request.Request(
                endpoint,
                data=body_bytes,
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    resp_data = json.loads(resp.read().decode("utf-8"))
                candidates = resp_data.get("candidates") or []
                if not candidates:
                    raise ValueError(f"Gemini ({label}/{model}) 未返回 candidates")
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                parsed = extract_json_object(text)
                print(f"[INFO] Gemini 汇总成功（{label}/{model}，第 {attempt} 次尝试）。")
                return sanitize_digest_payload(parsed, notices, today_str)
            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="replace")[:300]
                except OSError:
                    pass
                last_err = RuntimeError(f"Gemini ({label}/{model}) HTTP {e.code}: {err_body}")
                if e.code in (429, 503) and attempt < max_attempts:
                    wait_s = 4 * attempt
                    print(
                        f"[WARN] {last_err}，{wait_s} 秒后重试 ({attempt}/{max_attempts})...",
                        file=sys.stderr,
                    )
                    time.sleep(wait_s)
                    continue
                if e.code in (400, 401, 403, 404, 429, 500, 502, 503, 504):
                    print(f"[WARN] {last_err}，尝试下一个接口/模型...", file=sys.stderr)
                    return None
                raise last_err from e
            except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as e:
                last_err = e
                if isinstance(e, TimeoutError) and attempt < max_attempts:
                    wait_s = 4 * attempt
                    print(
                        f"[WARN] Gemini ({label}/{model}) 超时，{wait_s} 秒后重试 ({attempt}/{max_attempts})...",
                        file=sys.stderr,
                    )
                    time.sleep(wait_s)
                    continue
                print(f"[WARN] Gemini ({label}/{model}) 调用失败: {e}，尝试下一个接口/模型...", file=sys.stderr)
                return None
        return None

    for label, tmpl, model in endpoint_candidates:
        result = _try_candidate(label, tmpl, model)
        if result is not None:
            return result

    discovered = discover_studio_models(api_key)
    for model in discovered:
        result = _try_candidate("studio-v1beta", studio_v1beta, model)
        if result is not None:
            return result

    result = _try_candidate("vertex-v1", vertex_v1, primary_model)
    if result is not None:
        return result

    raise RuntimeError(f"所有 Gemini 模型调用均失败: {last_err}")


def build_fallback_digest(notices: list[dict[str, Any]], today_str: str) -> dict[str, Any]:
    """无 GEMINI_API_KEY 或接口不可用时的本地规则兜底汇总。"""
    important: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for item in notices:
        title = item["title"]
        if any(k in title for k in TEACHER_OR_NOISE_KEYWORDS):
            skipped.append(item)
        elif any(k in title for k in UNDERGRAD_ACTION_KEYWORDS):
            important.append(item)
        else:
            skipped.append(item)

    today_mmdd = today_str[5:]
    lines: list[str] = []
    reminders: list[dict[str, str]] = []

    if important:
        lines.append("【本科生关注/待办】")
        for idx, item in enumerate(important, 1):
            lines.append(f"{idx}. [{item['date']}] {item['title']}")
            lines.append(f"   链接：{item['url']}")
            if len(reminders) < 5:
                short_title = re.sub(r"^关于(?:开展|做好|转发)?", "", item["title"])
                short_title = re.sub(r"的通知$", "", short_title).strip()
                if len(short_title) > 28:
                    short_title = short_title[:28] + "…"
                reminders.append(
                    {
                        "id": item["id"],
                        "title": f"【教务】{short_title}",
                        "remind_at": f"{today_str} 10:00",
                        "deadline_text": "详见通知",
                        "notes": f"发布日期：{item['date']}\n请打开通知核对具体时间节点与操作要求。\n原文：{item['url']}",
                    }
                )
    else:
        lines.append("本次新增公告中未检测到明显与本科生直接相关的待办事项。")

    if skipped:
        lines.append(f"\n【已略过】教师向/考试通报等共 {len(skipped)} 条。")

    push_title = (
        f"南工大教务早报（{today_mmdd}）：{len(important)}项本科生相关"
        if important
        else f"南工大教务早报（{today_mmdd}）：{len(notices)}条常规通知"
    )
    return sanitize_digest_payload(
        {
            "has_important": bool(important),
            "push_title": push_title,
            "push_body": "\n".join(lines),
            "reminders": reminders,
        },
        notices,
        today_str,
    )


def load_calendar_events() -> list[dict[str, str]]:
    if not CALENDAR_EVENTS_FILE.exists():
        return []
    try:
        data = json.loads(CALENDAR_EVENTS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("events"), list):
            return [e for e in data["events"] if isinstance(e, dict)]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def escape_ics_text(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def update_calendar_and_write_ics(
    new_reminders: list[dict[str, str]],
    now_dt: datetime.datetime,
    overwrite: bool = False,
) -> None:
    """合并保留最近 50 条待办并生成 RFC 5545 日历订阅文件 output/jwc.ics。"""
    existing = [] if overwrite else load_calendar_events()
    merged: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in list(new_reminders) + existing:
        rid = str(item.get("id") or "").strip()
        if not rid or rid in seen_ids:
            continue
        seen_ids.add(rid)
        merged.append(item)
        if len(merged) >= MAX_CALENDAR_EVENTS:
            break

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CALENDAR_EVENTS_FILE.write_text(
        json.dumps({"events": merged}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    dtstamp = now_dt.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ics_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//NJTech JWC Notifier//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:南工大教务通知",
        "X-WR-TIMEZONE:Asia/Shanghai",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]

    for ev in merged:
        remind_at = str(ev.get("remind_at") or "").strip()
        try:
            start_dt = datetime.datetime.strptime(remind_at, "%Y-%m-%d %H:%M")
        except ValueError:
            start_dt = now_dt.replace(tzinfo=None, hour=10, minute=0, second=0, microsecond=0)
        end_dt = start_dt + datetime.timedelta(minutes=30)
        uid = re.sub(r"[^A-Za-z0-9_.-]", "-", str(ev.get("id") or "item"))
        ics_lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}@jwc.njtech.edu.cn",
                f"DTSTAMP:{dtstamp}",
                f"DTSTART;TZID=Asia/Shanghai:{start_dt.strftime('%Y%m%dT%H%M00')}",
                f"DTEND;TZID=Asia/Shanghai:{end_dt.strftime('%Y%m%dT%H%M00')}",
                f"SUMMARY:{escape_ics_text(str(ev.get('title') or '【教务】新通知'))}",
                f"DESCRIPTION:{escape_ics_text(str(ev.get('notes') or ''))}",
                "BEGIN:VALARM",
                "TRIGGER:-PT15M",
                "ACTION:DISPLAY",
                "DESCRIPTION:南工大教务提醒",
                "END:VALARM",
                "END:VEVENT",
            ]
        )

    ics_lines.append("END:VCALENDAR")
    ICS_FILE.write_bytes(("\r\n".join(ics_lines) + "\r\n").encode("utf-8"))


def build_bark_endpoint(bark_key: str) -> str:
    raw = bark_key.strip().rstrip("/")
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    return f"https://api.day.app/{urllib.parse.quote(raw, safe='')}"


def send_bark_push(
    bark_key: str, title: str, body: str, level: str = "active"
) -> None:
    endpoint = build_bark_endpoint(bark_key)
    payload = {
        "title": title,
        "body": body,
        "group": "南工大教务",
        "isArchive": "1",
        "url": LIST_URL,
        "level": level,
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        resp_text = resp.read().decode("utf-8", errors="replace")
    print(f"[INFO] Bark 推送完成: {resp_text[:200]}")


def write_step_summary(
    output_payload: dict[str, Any], candidates: list[dict[str, Any]]
) -> None:
    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    lines = [
        f"## {output_payload['push_title']}",
        "",
        f"- 生成时间：`{output_payload['generated_at']}`",
        f"- 本次处理新通知数：`{output_payload['new_count']}`",
        "",
        "### 早报内容",
        "",
        "```text",
        output_payload["push_body"],
        "```",
        "",
    ]
    if output_payload["reminders"]:
        lines.append("### 已生成苹果提醒事项（Reminders）")
        lines.append("")
        lines.append("| 提醒标题 | 提醒时间 | 原文截止时间 |")
        lines.append("| --- | --- | --- |")
        for rem in output_payload["reminders"]:
            lines.append(
                f"| {rem['title']} | `{rem['remind_at']}` | {rem['deadline_text']} |"
            )
        lines.append("")
    if candidates:
        lines.append("### 本次扫描到的公告明细")
        lines.append("")
        lines.append("| 日期 | 标题 |")
        lines.append("| --- | --- |")
        for c in candidates:
            lines.append(f"| {c['date']} | [{c['title']}]({c['url']}) |")
        lines.append("")

    try:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError as e:
        print(f"[WARN] 写入 GITHUB_STEP_SUMMARY 失败: {e}", file=sys.stderr)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="南工大教务处通知监控与每日早报")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="演练模式：不修改 data/seen_notices.json，不发送 Bark 推送，仅打印结果",
    )
    p.add_argument(
        "--offline",
        action="store_true",
        help="离线模式：不抓取详情页网络内容，仅根据本地列表页解析",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="忽略已读记录，重新汇总最近 14 天通知",
    )
    p.add_argument(
        "--html-file",
        type=str,
        default="",
        help="从本地 HTML 文件读取公告列表页（用于离线测试）",
    )
    p.add_argument(
        "--out",
        type=str,
        default="",
        help="在 --dry-run 时将预览 JSON 额外写入指定路径",
    )
    return p.parse_args()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args()
    now = now_bjt()
    today_str = now.strftime("%Y-%m-%d")
    today_mmdd = now.strftime("%m-%d")
    generated_at = now.isoformat(timespec="seconds")

    force_digest = args.force or (
        os.getenv("FORCE_DIGEST", "false").strip().lower() == "true"
    )
    push_when_empty = os.getenv("PUSH_WHEN_EMPTY", "false").strip().lower() == "true"
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    bark_key = os.getenv("BARK_KEY", "").strip()

    if args.html_file:
        html_path = Path(args.html_file)
        html_text = decode_html_bytes(html_path.read_bytes())
        print(f"[INFO] 已从本地文件读取列表页: {html_path}")
    else:
        print(f"[INFO] 正在抓取教务处公告列表: {LIST_URL}")
        html_text, _ = http_get_text(LIST_URL, timeout=20)

    all_notices = parse_list_html(html_text, base_url=LIST_URL)
    if not all_notices:
        print("[ERROR] 未能从列表页解析出任何公告，请检查网页结构是否变化。", file=sys.stderr)
        return 1
    print(f"[INFO] 列表页共解析出 {len(all_notices)} 条公告。")

    seen_state = load_seen_state()
    seen_ids = seen_state.get("seen_ids", [])
    candidates, is_initial_or_forced = select_candidate_notices(
        all_notices, seen_ids, now.date(), force_digest
    )
    print(
        f"[INFO] 待汇总通知数: {len(candidates)} "
        f"({'首次/强制汇总模式' if is_initial_or_forced else '日常增量模式'})"
    )

    if not candidates:
        output_payload = {
            "generated_at": generated_at,
            "batch_id": today_str,
            "new_count": 0,
            "has_important": False,
            "push_title": f"南工大教务早报（{today_mmdd}）：今日无新通知",
            "push_body": "教务处官网过去24小时暂无新增公告通知。",
            "reminders": [],
        }
        if args.dry_run:
            print(json.dumps(output_payload, ensure_ascii=False, indent=2))
            if args.out:
                Path(args.out).write_text(
                    json.dumps(output_payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            return 0

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        LATEST_FILE.write_text(
            json.dumps(output_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if not ICS_FILE.exists():
            update_calendar_and_write_ics([], now)
        write_step_summary(output_payload, [])
        if bark_key and push_when_empty:
            send_bark_push(
                bark_key,
                output_payload["push_title"],
                output_payload["push_body"],
                level="passive",
            )
        return 0

    enriched: list[dict[str, Any]] = []
    for item in candidates:
        record = dict(item)
        if args.offline:
            record["content"] = "（离线演练模式，未抓取正文）"
            record["attachments"] = []
        else:
            detail = fetch_detail(item["url"])
            record["content"] = detail["content"]
            record["attachments"] = detail["attachments"]
        enriched.append(record)

    if gemini_api_key and not (args.dry_run and args.offline):
        try:
            print("[INFO] 正在调用 Gemini API 进行本科生视角汇总...")
            digest = summarize_with_gemini(enriched, today_str, gemini_api_key)
        except Exception as e:  # noqa: BLE001
            print(f"[WARN] Gemini 汇总失败，降级为规则汇总: {e}", file=sys.stderr)
            digest = build_fallback_digest(enriched, today_str)
    else:
        if not gemini_api_key:
            print("[INFO] 未配置 GEMINI_API_KEY，使用规则兜底汇总。")
        digest = build_fallback_digest(enriched, today_str)

    output_payload = {
        "generated_at": generated_at,
        "batch_id": today_str,
        "new_count": len(enriched),
        "has_important": digest["has_important"],
        "push_title": digest["push_title"],
        "push_body": digest["push_body"],
        "reminders": digest["reminders"],
    }

    if args.dry_run:
        print(json.dumps(output_payload, ensure_ascii=False, indent=2))
        if args.out:
            Path(args.out).write_text(
                json.dumps(output_payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return 0

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LATEST_FILE.write_text(
        json.dumps(output_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    update_calendar_and_write_ics(
        output_payload["reminders"], now, overwrite=is_initial_or_forced
    )

    new_seen_ids = [n["id"] for n in all_notices] + list(seen_ids)
    save_seen_state(new_seen_ids, generated_at)
    write_step_summary(output_payload, enriched)

    if bark_key:
        level = "active" if output_payload["has_important"] else "passive"
        send_bark_push(
            bark_key,
            output_payload["push_title"],
            output_payload["push_body"],
            level=level,
        )
    else:
        print("[INFO] 未配置 BARK_KEY，已跳过 Bark 推送（已生成 output/latest.json）。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
