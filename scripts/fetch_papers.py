#!/usr/bin/env python3
"""
Econ Journal Daily v3 — 经济学权威期刊 + 顶级工作论文每日自动聚合与智能评分脚本
覆盖范围：
  1. 50 本英文 ECONOMICS 期刊（西财 2025 目录 A+(TOP) / A1 / A2）
  2. 10 本中文 经济学 期刊（西财 2025 目录 A+(TOP) / A，含官网直采 + OpenAlex 宽窗口兜底）
  3. 3 大顶级 Working Papers（NBER / CEPR / IZA，官方 RSS + RePEc IDEAS RSS 双通道）
增强能力：
  - Semantic Scholar 免费批量接口补全 Elsevier 等缺失摘要
  - DeepSeek API 智能语义评分（1-5星）+ 6大研究方向归类 + 中文三行速览（自动控费）
"""

import email.utils
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests

ROOT = Path(__file__).resolve().parent.parent
JOURNALS_FILE = ROOT / "journals.json"
DATA_FILE = ROOT / "data" / "papers.json"

OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "").strip() or "econ-daily@example.com"
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "45"))
CN_LOOKBACK_DAYS = int(os.getenv("CN_LOOKBACK_DAYS", "240"))
WP_LOOKBACK_DAYS = int(os.getenv("WP_LOOKBACK_DAYS", "21"))
ARCHIVE_KEEP_DAYS = int(os.getenv("ARCHIVE_KEEP_DAYS", "120"))
MAX_ARCHIVE_PAPERS = int(os.getenv("MAX_ARCHIVE_PAPERS", "2500"))

# DeepSeek / OpenAI 兼容接口配置
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_BASE_URL = (os.getenv("LLM_BASE_URL", "").strip() or "https://api.deepseek.com/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "").strip() or "deepseek-chat"
AI_BACKFILL_DAYS = int(os.getenv("AI_BACKFILL_DAYS", "7"))
MAX_AI_PER_RUN = int(os.getenv("MAX_AI_PER_RUN", "80"))

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 "
        f"EconJournalDaily/3.0 (mailto:{CONTACT_EMAIL})"
    )
})

# 六大研究方向（与前端一键筛选按钮严格一致）
DIRECTIONS = [
    "AI与劳动力市场",
    "家庭金融消费与生育",
    "城镇化与城乡区域",
    "气候环境与农业",
    "性别分配与社会流动",
    "历史冲击与公共政策",
    "其他经济学",
]

# 仅作为未开 AI 时的轻量兜底分类规则（开启 DeepSeek 后完全由大模型综合语义判断）
FALLBACK_DIRECTION_RULES = {
    "AI与劳动力市场": ["artificial intelligence", "llm", "large language model", "automation", "robot", "task", "occupation", "job posting", "hiring", "skill", "labor market", "labour market", "employment", "wage", "人工智能", "大模型", "自动化", "机器人", "就业", "招聘", "职业", "劳动力"],
    "家庭金融消费与生育": ["household finance", "consumption", "saving", "fertility", "birth", "childcare", "marriage", "mortgage", "credit card", "pension", "retirement", "家庭金融", "消费", "储蓄", "生育", "育儿", "婚姻", "养老", "负债"],
    "城镇化与城乡区域": ["urban", "urbanization", "city", "cities", "regional", "spatial", "housing", "migration", "hukou", "rural-urban", "agglomeration", "infrastructure", "城镇化", "城市", "区域", "城乡", "空间", "住房", "迁移", "户籍", "县域"],
    "气候环境与农业": ["climate", "temperature", "heat", "weather", "drought", "flood", "pollution", "emission", "carbon", "environment", "green", "patent", "agriculture", "agricultural", "farm", "crop", "energy", "气候", "高温", "极端天气", "环境", "污染", "排污", "碳排放", "绿色", "农业", "农村", "农民"],
    "性别分配与社会流动": ["gender", "women", "female", "inequality", "income distribution", "wealth gap", "intergenerational", "mobility", "education", "poverty", "性别", "女性", "收入差距", "收入分配", "不平等", "共同富裕", "代际", "社会流动"],
    "历史冲击与公共政策": ["historical", "history", "war", "colonial", "institution", "reform", "tax", "fiscal", "invoice", "vat", "subsidy", "policy", "governance", "regulation", "corruption", "历史", "冲击", "制度", "改革", "税收", "发票", "财政", "政策", "治理", "规制"],
}

FALLBACK_METHOD_RULES = {
    "因果识别": ["causal", "difference-in-differences", "did", "event study", "natural experiment", "quasi-experiment", "instrumental variable", "regression discontinuity", "rdd", "shift-share", "bartik", "synthetic control", "双重差分", "事件研究", "准自然实验", "工具变量", "断点回归", "因果"],
    "机器学习/文本/LLM": ["machine learning", "text analysis", "nlp", "large language model", "llm", "transformer", "satellite", "nighttime light", "remote sensing", "big data", "机器学习", "文本分析", "大语言模型", "卫星", "夜间灯光", "大数据"],
    "微观数据匹配": ["administrative data", "microdata", "matched employer-employee", "household survey", "panel data", "chfs", "cfps", "census", "微观数据", "行政数据", "入户调查", "普查", "数据匹配"],
    "中国情境": ["china", "chinese", "beijing", "shanghai", "province", "prefecture", "county", "中国", "省级", "地级市", "县域", "我国"],
}

# Working Paper 多源 RSS（官方优先，RePEc IDEAS 兜底）
WP_FEEDS = [
    {
        "journal": "NBER Working Papers",
        "short": "NBER",
        "issn": "WP-NBER",
        "urls": [
            "https://back.nber.org/rss/new.xml",
            "https://www.nber.org/rss/new.xml",
            "https://ideas.repec.org/rss/nbrnberwo.xml",
        ],
    },
    {
        "journal": "CEPR Discussion Papers",
        "short": "CEPR",
        "issn": "WP-CEPR",
        "urls": [
            "https://ideas.repec.org/rss/cprceprdp.xml",
            "https://cepr.org/rss/discussion-papers",
        ],
    },
    {
        "journal": "IZA Discussion Papers",
        "short": "IZA",
        "issn": "WP-IZA",
        "urls": [
            "https://ideas.repec.org/rss/izaizadps.xml",
            "https://docs.iza.org/rss/dp.xml",
        ],
    },
]

# 中文 10 本期刊官网直采候选入口（超时即平滑跳过，由 OpenAlex 宽窗口兜底）
CN_WEB_ENDPOINTS = {
    "0577-9154": ["http://www.erj.cn/cn/mlInfo.aspx", "http://www.erj.cn/"],
    "2095-1086": ["https://ceq.ccer.pku.edu.cn/dqml/index.htm", "https://ceq.ccer.pku.edu.cn/"],
    "1002-9621": ["http://www.jweonline.cn/CN/1002-9621/current.shtml", "http://www.jweonline.cn/"],
    "1002-7246": ["http://www.jryj.org.cn/CN/1002-7246/current.shtml", "http://www.jryj.org.cn/"],
    "1006-480X": ["http://ciejournal.ajcass.com/Magazine/Show", "http://ciejournal.ajcass.com/"],
    "1003-2886": ["http://www.asc.org.cn/kjyj/", "http://www.asc.org.cn/"],
    "1000-3894": ["http://www.jqte.net/sljjjsjjyj/ch/reader/issue_browser.aspx", "http://www.jqte.net/"],
    "1003-5656": ["https://jjxj.swufe.edu.cn/CN/1003-5656/current.shtml", "https://jjxj.swufe.edu.cn/"],
    "1002-8870": ["http://zgncjj.crecrs.org/Magazine/Show", "http://zgncjj.crecrs.org/"],
    "1002-8102": ["http://cmjj.ajcass.com/Magazine/Show", "http://cmjj.ajcass.com/"],
}


class AnchorExtractor(HTMLParser):
    """零依赖轻量 HTML 链接提取器，用于中文期刊官网目录解析。"""

    def __init__(self) -> None:
        super().__init__()
        self.links: List[Tuple[str, str, str]] = []
        self._stack_classes: List[str] = []
        self._in_a = False
        self._cur_href = ""
        self._cur_text: List[str] = []
        self._cur_parent_cls = ""

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr_map = dict(attrs)
        cls = (attr_map.get("class") or "").strip()
        if tag.lower() == "a":
            self._in_a = True
            self._cur_href = (attr_map.get("href") or "").strip()
            self._cur_text = []
            parent_cls = self._stack_classes[-1] if self._stack_classes else ""
            self._cur_parent_cls = f"{parent_cls} {cls}".strip()
        self._stack_classes.append(cls)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._in_a:
            text = "".join(self._cur_text).strip()
            if self._cur_href and text:
                self.links.append((self._cur_href, text, self._cur_parent_cls))
            self._in_a = False
            self._cur_href = ""
            self._cur_text = []
        if self._stack_classes:
            self._stack_classes.pop()

    def handle_data(self, data: str) -> None:
        if self._in_a:
            self._cur_text.append(data)


def clean_text(text: Optional[str]) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_issn(issn: str) -> str:
    return re.sub(r"[^0-9Xx]", "", issn).upper()


def reconstruct_abstract(inverted_index: Optional[Dict[str, List[int]]]) -> str:
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    pos_word: Dict[int, str] = {}
    for word, positions in inverted_index.items():
        for pos in positions:
            pos_word[pos] = word
    if not pos_word:
        return ""
    return clean_text(" ".join(pos_word[i] for i in sorted(pos_word.keys())))


def make_paper_id(doi: str, title: str, journal_short: str) -> str:
    if doi:
        clean_doi = doi.lower().replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
        if clean_doi:
            return f"doi:{clean_doi}"
    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", title.lower())[:64]
    return f"title:{journal_short.lower()}:{slug}"


def is_junk_item(title: str) -> bool:
    if not title or len(title.strip()) < 5:
        return True
    t = title.strip().lower()
    junk_patterns = [
        r"^editorial board$",
        r"^table of contents$",
        r"^front matter$",
        r"^back matter$",
        r"^issue information$",
        r"^corrigendum",
        r"^erratum",
        r"^cover image",
        r"^masthead",
        r"^announcement",
        r"^contents$",
        r"^index$",
        r"^投稿须知",
        r"^征稿启事",
        r"^本刊启事",
        r"^目录$",
        r"^编委会",
        r"^期刊简介",
        r"^联系我们",
        r"^版权声明",
        r"^订阅",
        r"^关于本刊",
        r"^首页$",
        r"^更多",
        r"^过刊浏览",
        r"^当期目录",
    ]
    return any(re.search(pat, t) for pat in junk_patterns)


def fallback_classify(title: str, abstract: str) -> Tuple[str, List[str]]:
    blob = f"{title} {abstract}".lower()
    best_dir = "其他经济学"
    best_hits = 0
    for d, kws in FALLBACK_DIRECTION_RULES.items():
        hits = sum(1 for kw in kws if kw in blob)
        if hits > best_hits:
            best_hits = hits
            best_dir = d

    tags = []
    for tag, kws in FALLBACK_METHOD_RULES.items():
        if any(kw in blob for kw in kws):
            tags.append(tag)
    return best_dir, tags[:4]


def load_journals() -> List[Dict[str, Any]]:
    with open(JOURNALS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def load_existing_papers() -> Dict[str, Dict[str, Any]]:
    if not DATA_FILE.exists():
        return {}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
        papers = payload.get("papers", [])
        return {p["id"]: p for p in papers if p.get("id") and not str(p["id"]).startswith("demo-")}
    except Exception as exc:
        print(f"[WARN] 读取历史数据失败，将重新初始化: {exc}")
        return {}


def parse_rss_date(date_str: str, default_date: str) -> str:
    if not date_str:
        return default_date
    date_str = date_str.strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", date_str)
    if m:
        return m.group(0)
    try:
        dt = email.utils.parsedate_to_datetime(date_str)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return default_date


# ============================================================
# 1. OpenAlex 抓取（英文 50 刊 + 中文 10 刊宽窗口）
# ============================================================
def fetch_from_openalex(
    journals: List[Dict[str, Any]],
    from_date: str,
    issn_map: Dict[str, Dict[str, Any]],
    label: str = "EN",
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    if not journals:
        return results

    chunk_size = 12 if OPENALEX_API_KEY else 5
    max_pages = 5 if OPENALEX_API_KEY else 1

    for idx in range(0, len(journals), chunk_size):
        chunk = journals[idx : idx + chunk_size]
        issn_filter = "|".join(j["issn"] for j in chunk)
        cursor = "*"
        pages = 0

        while cursor and pages < max_pages:
            params: Dict[str, Any] = {
                "filter": f"primary_location.source.issn:{issn_filter},from_publication_date:{from_date}",
                "sort": "publication_date:desc",
                "per-page": 100,
                "cursor": cursor,
                "select": "id,doi,title,publication_date,authorships,primary_location,open_access,abstract_inverted_index,type",
            }
            if OPENALEX_API_KEY:
                params["api_key"] = OPENALEX_API_KEY
            else:
                params["mailto"] = CONTACT_EMAIL

            try:
                resp = SESSION.get("https://api.openalex.org/works", params=params, timeout=30)
                if resp.status_code in (401, 403, 429):
                    print(f"[WARN] OpenAlex ({label}) 批次 {idx // chunk_size + 1} 受限 (HTTP {resp.status_code})，已跳过翻页。")
                    break
                resp.raise_for_status()
                data = resp.json()
            except Exception as exc:
                print(f"[WARN] OpenAlex ({label}) 批次 {idx // chunk_size + 1} 请求异常: {exc}")
                break

            works = data.get("results", [])
            if not works:
                break

            for w in works:
                title = clean_text(w.get("title"))
                if is_junk_item(title):
                    continue

                source = (w.get("primary_location") or {}).get("source") or {}
                candidate_issns = []
                if source.get("issn_l"):
                    candidate_issns.append(source["issn_l"])
                if isinstance(source.get("issn"), list):
                    candidate_issns.extend(source["issn"])

                matched_journal = None
                for ci in candidate_issns:
                    norm = normalize_issn(ci)
                    if norm in issn_map:
                        matched_journal = issn_map[norm]
                        break
                if not matched_journal:
                    continue

                authors = [
                    (a.get("author") or {}).get("display_name", "").strip()
                    for a in (w.get("authorships") or [])
                ]
                authors = [a for a in authors if a]

                doi = (w.get("doi") or "").strip()
                landing_url = (w.get("primary_location") or {}).get("landing_page_url") or ""
                oa_url = (w.get("open_access") or {}).get("oa_url") or ""
                url = doi or landing_url or oa_url or matched_journal.get("url", "")
                abstract = reconstruct_abstract(w.get("abstract_inverted_index"))
                pub_date = (w.get("publication_date") or "")[:10]
                direction, tags = fallback_classify(title, abstract)

                results.append({
                    "id": make_paper_id(doi, title, matched_journal["short"]),
                    "title": title,
                    "cn_title": "",
                    "authors": authors[:10],
                    "journal": matched_journal["name"],
                    "journal_short": matched_journal["short"],
                    "issn": matched_journal["issn"],
                    "tier": matched_journal["tier"],
                    "lang": matched_journal["lang"],
                    "publication_date": pub_date,
                    "doi": doi,
                    "url": url,
                    "oa_url": oa_url,
                    "abstract": abstract,
                    "summary_3lines": "",
                    "ai_score": 0,
                    "ai_reason": "",
                    "direction": direction,
                    "tags": tags,
                    "source": "OpenAlex",
                })

            next_cursor = (data.get("meta") or {}).get("next_cursor")
            if not next_cursor or len(works) < 100:
                break
            cursor = next_cursor
            pages += 1
            time.sleep(0.2)

    print(f"[INFO] OpenAlex ({label}) 共抓取 {len(results)} 篇论文。")
    return results


# ============================================================
# 2. Crossref 免费兜底（针对 OpenAlex 未命中的期刊）
# ============================================================
def fetch_from_crossref(
    journals: List[Dict[str, Any]],
    from_date: str,
    existing_journals_with_hits: set,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    targets = [j for j in journals if j["lang"] in ("EN", "CN") and j["issn"] not in existing_journals_with_hits]
    if not targets:
        return results

    print(f"[INFO] 使用 Crossref 为 {len(targets)} 本期刊进行兜底补充...")
    for j in targets:
        url = f"https://api.crossref.org/journals/{j['issn']}/works"
        params = {
            "filter": f"from-pub-date:{from_date}",
            "sort": "published",
            "order": "desc",
            "rows": 25,
            "mailto": CONTACT_EMAIL,
        }
        try:
            resp = SESSION.get(url, params=params, timeout=20)
            if resp.status_code != 200:
                continue
            items = (resp.json().get("message") or {}).get("items", [])
        except Exception:
            continue

        for item in items:
            titles = item.get("title") or []
            title = clean_text(titles[0] if titles else "")
            if is_junk_item(title):
                continue

            authors = []
            for a in item.get("author") or []:
                full = f"{a.get('given', '')} {a.get('family', '')}".strip()
                if full:
                    authors.append(full)

            date_parts = None
            for key in ("published-online", "published-print", "published", "issued", "created"):
                dp = (item.get(key) or {}).get("date-parts")
                if dp and dp[0]:
                    date_parts = dp[0]
                    break
            if date_parts:
                y = date_parts[0]
                m = date_parts[1] if len(date_parts) > 1 else 1
                d = date_parts[2] if len(date_parts) > 2 else 1
                pub_date = f"{y:04d}-{m:02d}-{d:02d}"
            else:
                pub_date = from_date

            raw_doi = (item.get("DOI") or "").strip()
            doi = f"https://doi.org/{raw_doi}" if raw_doi else ""
            abstract = clean_text(item.get("abstract"))
            direction, tags = fallback_classify(title, abstract)

            results.append({
                "id": make_paper_id(doi, title, j["short"]),
                "title": title,
                "cn_title": "",
                "authors": authors[:10],
                "journal": j["name"],
                "journal_short": j["short"],
                "issn": j["issn"],
                "tier": j["tier"],
                "lang": j["lang"],
                "publication_date": pub_date,
                "doi": doi,
                "url": doi or item.get("URL") or j.get("url", ""),
                "oa_url": "",
                "abstract": abstract,
                "summary_3lines": "",
                "ai_score": 0,
                "ai_reason": "",
                "direction": direction,
                "tags": tags,
                "source": "Crossref",
            })
        time.sleep(0.15)

    print(f"[INFO] Crossref 补充抓取 {len(results)} 篇论文。")
    return results


# ============================================================
# 3. 顶级 Working Papers 抓取（NBER / CEPR / IZA）
# ============================================================
def fetch_working_papers(from_date: str, today_str: str) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []

    for feed in WP_FEEDS:
        fetched_for_series = 0
        for feed_url in feed["urls"]:
            try:
                resp = SESSION.get(feed_url, timeout=25)
                if resp.status_code != 200 or not resp.content:
                    continue
                root = ET.fromstring(resp.content)
            except Exception as exc:
                print(f"[WARN] WP RSS ({feed['short']}) {feed_url} 拉取跳过: {exc}")
                continue

            items = root.findall(".//item")
            if not items:
                items = root.findall(".//{http://purl.org/rss/1.0/}item")
            if not items:
                items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
            if not items:
                continue

            for item in items[:60]:
                def get_child_text(names: List[str]) -> str:
                    for child in item:
                        local = child.tag.split("}")[-1].lower()
                        if local in names:
                            if local == "link" and not (child.text or "").strip():
                                href = child.attrib.get("href", "")
                                if href:
                                    return href.strip()
                            if child.text and child.text.strip():
                                return child.text.strip()
                    return ""

                raw_title = clean_text(get_child_text(["title"]))
                if is_junk_item(raw_title):
                    continue

                title = raw_title
                authors: List[str] = []
                by_match = re.split(r"\s+--\s+by\s+", raw_title, maxsplit=1, flags=re.IGNORECASE)
                if len(by_match) == 2:
                    title = by_match[0].strip()
                    authors = [a.strip() for a in re.split(r",| and ", by_match[1]) if a.strip()]

                if not authors:
                    creator = clean_text(get_child_text(["creator", "author"]))
                    if creator:
                        authors = [a.strip() for a in re.split(r"[;,]|\band\b", creator) if a.strip()]

                link = get_child_text(["link", "guid"])
                desc = clean_text(get_child_text(["description", "summary", "content"]))
                if not authors and desc.lower().startswith("by "):
                    parts = re.split(r"\.\s+|;\s+", desc[3:], maxsplit=1)
                    if len(parts) == 2 and len(parts[0]) < 140:
                        authors = [a.strip() for a in re.split(r",|\band\b", parts[0]) if a.strip()]
                        desc = parts[1].strip()

                raw_date = get_child_text(["pubdate", "date", "published", "updated"])
                pub_date = parse_rss_date(raw_date, today_str)
                if pub_date < from_date:
                    continue

                direction, tags = fallback_classify(title, desc)
                results.append({
                    "id": make_paper_id("", title, feed["short"]),
                    "title": title,
                    "cn_title": "",
                    "authors": authors[:10],
                    "journal": feed["journal"],
                    "journal_short": feed["short"],
                    "issn": feed["issn"],
                    "tier": "WP",
                    "lang": "WP",
                    "publication_date": pub_date,
                    "doi": "",
                    "url": link,
                    "oa_url": link if "nber.org" in link or "iza.org" in link else "",
                    "abstract": desc,
                    "summary_3lines": "",
                    "ai_score": 0,
                    "ai_reason": "",
                    "direction": direction,
                    "tags": tags,
                    "source": f"{feed['short']} RSS",
                })
                fetched_for_series += 1

            if fetched_for_series > 0:
                print(f"[INFO] {feed['short']} 工作论文抓取成功: {fetched_for_series} 篇 ({feed_url})")
                break

    print(f"[INFO] Working Papers 合计抓取 {len(results)} 篇。")
    return results


# ============================================================
# 4. 中文 10 本经济学顶刊官网直采（零依赖容错解析）
# ============================================================
def extract_cn_articles_from_html(html: str, base_url: str, journal: Dict[str, Any], today_str: str) -> List[Dict[str, Any]]:
    parser = AnchorExtractor()
    try:
        parser.feed(html)
    except Exception:
        pass

    found: List[Dict[str, Any]] = []
    seen_titles = set()

    article_href_patterns = [
        r"/CN/10\.",
        r"/CN/Y\d{4}/",
        r"/CN/abstract/",
        r"/abstract/",
        r"/Magazine/Show\?id=",
        r"Article",
        r"view_abstract",
        r"mlInfo",
        r"content_\d+",
        r"/\d{4}/\d+/",
    ]
    href_regex = re.compile("|".join(article_href_patterns), re.IGNORECASE)

    for href, raw_text, cls_str in parser.links:
        text = clean_text(raw_text)
        if not text or len(text) < 8 or len(text) > 95:
            continue
        cn_chars = len(re.findall(r"[\u4e00-\u9fff]", text))
        if cn_chars < 6:
            continue
        if is_junk_item(text):
            continue
        if any(bad in text for bad in ["通知", "公告", "征稿", "会议", "论坛", "投稿", "下载", "声明", "启事", "选题", "获奖", "评优", "版权", "订阅", "招聘"]):
            continue

        is_article_link = bool(href_regex.search(href)) or any(
            k in cls_str.lower() for k in ["title", "article", "wenzhang", "mulu", "list"]
        )
        if not is_article_link:
            continue

        if text in seen_titles:
            continue
        seen_titles.add(text)

        full_url = urljoin(base_url, href)
        direction, tags = fallback_classify(text, "")
        if "中国情境" not in tags:
            tags = ["中国情境"] + tags[:3]

        found.append({
            "id": make_paper_id("", text, journal["short"]),
            "title": text,
            "cn_title": "",
            "authors": [],
            "journal": journal["name"],
            "journal_short": journal["short"],
            "issn": journal["issn"],
            "tier": journal["tier"],
            "lang": "CN",
            "publication_date": today_str,
            "doi": "",
            "url": full_url,
            "oa_url": "",
            "abstract": "",
            "summary_3lines": "",
            "ai_score": 0,
            "ai_reason": "",
            "direction": direction,
            "tags": tags,
            "source": "期刊官网",
        })
        if len(found) >= 18:
            break

    return found


def fetch_cn_journals_direct(cn_journals: List[Dict[str, Any]], today_str: str) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for j in cn_journals:
        urls = CN_WEB_ENDPOINTS.get(j["issn"], [j.get("url", "")])
        for u in urls:
            if not u:
                continue
            try:
                resp = SESSION.get(u, timeout=12, verify=True)
                if resp.status_code != 200 or len(resp.content) < 500:
                    continue
                resp.encoding = resp.apparent_encoding or "utf-8"
                articles = extract_cn_articles_from_html(resp.text, u, j, today_str)
                if articles:
                    print(f"[INFO] 中文刊官网直采命中 {j['name']}: {len(articles)} 篇")
                    results.extend(articles)
                    break
            except Exception as exc:
                print(f"[WARN] 中文刊官网 {j['name']} ({u}) 连接跳过: {exc}")
        time.sleep(0.2)

    print(f"[INFO] 中文期刊官网直采合计 {len(results)} 篇。")
    return results


# ============================================================
# 5. Semantic Scholar 免费批量补全缺失摘要（Elsevier 等）
# ============================================================
def backfill_missing_abstracts_s2(papers: List[Dict[str, Any]]) -> None:
    targets = [p for p in papers if not p.get("abstract") and p.get("doi")]
    targets = targets[:120]
    if not targets:
        return

    print(f"[INFO] 正在通过 Semantic Scholar 免费接口为 {len(targets)} 篇缺摘要论文补抓摘要...")
    filled = 0
    for i in range(0, len(targets), 60):
        batch = targets[i : i + 60]
        doi_to_paper = {}
        ids = []
        for p in batch:
            clean_doi = p["doi"].replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
            if clean_doi:
                ids.append(f"DOI:{clean_doi}")
                doi_to_paper[clean_doi.lower()] = p
        if not ids:
            continue

        try:
            resp = SESSION.post(
                "https://api.semanticscholar.org/graph/v1/paper/batch",
                params={"fields": "externalIds,abstract,tldr"},
                json={"ids": ids},
                timeout=25,
            )
            if resp.status_code != 200:
                print(f"[WARN] Semantic Scholar 批量接口返回 HTTP {resp.status_code}，跳过本批。")
                break
            rows = resp.json()
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                ext = row.get("externalIds") or {}
                raw_doi = (ext.get("DOI") or "").lower().strip()
                p = doi_to_paper.get(raw_doi)
                if not p:
                    continue
                abs_text = clean_text(row.get("abstract"))
                tldr_text = clean_text((row.get("tldr") or {}).get("text"))
                if abs_text:
                    p["abstract"] = abs_text
                    filled += 1
                elif tldr_text:
                    p["abstract"] = f"[TLDR] {tldr_text}"
                    filled += 1
        except Exception as exc:
            print(f"[WARN] Semantic Scholar 补抓跳过: {exc}")
            break
        time.sleep(1.0)

    print(f"[INFO] Semantic Scholar 成功补全 {filled} 篇摘要。")


# ============================================================
# 6. DeepSeek 智能评分 + 6大方向归类 + 中文三行速览
# ============================================================
AI_SYSTEM_PROMPT = """你是一位服务于中国顶尖经济学博士生的资深实证经济学研究助手。
请结合论文的标题、摘要、研究问题、数据来源、识别策略与潜在研究启发进行综合判断（严禁机械数关键词），严格返回一个合法 JSON 对象（不要输出任何额外解释或 Markdown 代码块）。

【重点关注的六大研究方向（请精准归入最贴切的一项，若均不相关则填"其他经济学"）】
1. "AI与劳动力市场"：人工智能、技术变革与劳动力市场（职业任务、招聘需求、自动化、就业结构等）。
2. "家庭金融消费与生育"：家庭金融、居民消费与生育决策。
3. "城镇化与城乡区域"：城镇化、区域发展与城乡经济。
4. "气候环境与农业"：气候变化、极端天气、环境规制、绿色创新与农业经济。
5. "性别分配与社会流动"：性别差异、收入分配与代际社会流动。
6. "历史冲击与公共政策"：历史冲击、公共政策、财税制度与制度变迁。

【重点偏好与打分准则】
- 方法加分：可信因果推断、DID、事件研究、准自然实验、机器学习、文本分析、大语言模型、微观数据匹配、新型经济学测度方法。
- 实证质量加分：独特数据来源、创新变量构建、明确经济机制、可复刻研究设计。
- 5星标准：高度契合上述六大方向之一，且兼具可信因果识别/创新数据方法，尤其与中国情境或可迁移至中国实证研究高度相关。
- 4星标准：较强契合上述方向，或方法/数据/研究设计极具可借鉴性，值得精读。
- 3星标准：有一定相关性或作为顶尖期刊代表作值得扫一眼了解前沿。
- 1-2星标准：纯数理理论或与上述方向及实证方法关联很弱。

【必须返回的 JSON 字段格式】
{
  "cn_title": "精准流畅的中文标题（若原标题已是中文则填空字符串\"\"）",
  "score": 4,
  "direction": "上述7个方向名称之一",
  "method_tags": ["最多3个简短标签，如 DID / 文本分析 / 微观数据 / 中国情境 / 政策评估 / 工具变量"],
  "reason": "不超过45字的一句话推荐理由，点明核心识别策略、数据亮点或可迁移启发",
  "summary_3lines": "问题：...\n数据与识别：...\n结论与启发：..."
}"""


def call_llm_json(user_content: str) -> Optional[Dict[str, Any]]:
    endpoint = f"{LLM_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
    }

    models_to_try = [LLM_MODEL]
    if "deepseek" in LLM_BASE_URL:
        for fallback_m in ("deepseek-chat", "deepseek-flash"):
            if fallback_m not in models_to_try:
                models_to_try.append(fallback_m)

    for model_name in models_to_try:
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": AI_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.2,
            "max_tokens": 450,
            "response_format": {"type": "json_object"},
        }
        if "flash" in model_name.lower():
            payload["thinking"] = {"type": "disabled"}

        try:
            resp = SESSION.post(endpoint, headers=headers, json=payload, timeout=35)
            if resp.status_code == 400 and ("thinking" in payload or "response_format" in payload):
                payload.pop("thinking", None)
                payload.pop("response_format", None)
                resp = SESSION.post(endpoint, headers=headers, json=payload, timeout=35)

            if resp.status_code in (401, 402):
                print(f"[ERROR] LLM API 鉴权失败或余额不足 (HTTP {resp.status_code})，已中止本轮 AI 速览。")
                return {"__abort__": True}
            if resp.status_code == 404:
                print(f"[WARN] 模型 {model_name} 不可用 (HTTP 404)，尝试备选模型...")
                continue

            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"].strip()
            content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.DOTALL)
            return json.loads(content)
        except Exception as exc:
            print(f"[WARN] LLM 调用异常 ({model_name}): {exc}")
            continue
    return None


def enrich_with_llm(papers: List[Dict[str, Any]], today_str: str) -> None:
    if not LLM_API_KEY:
        print("[INFO] 未配置 LLM_API_KEY，跳过 AI 智能评分与速览（纯 0 元原生模式）。")
        return

    backfill_cutoff = (datetime.strptime(today_str, "%Y-%m-%d") - timedelta(days=AI_BACKFILL_DAYS)).strftime("%Y-%m-%d")

    candidates = [
        p for p in papers
        if not p.get("ai_score")
        and (
            (p.get("publication_date") or "") >= backfill_cutoff
            or (p.get("fetched_date") or "") >= backfill_cutoff
        )
    ]

    tier_priority = {"A+(TOP)": 0, "WP": 1, "A1": 2, "A": 3, "A2": 4}
    candidates.sort(
        key=lambda p: (tier_priority.get(p.get("tier", "A2"), 5), -(int(re.sub(r"\D", "", p.get("publication_date") or "0") or 0)))
    )
    candidates = candidates[:MAX_AI_PER_RUN]

    if not candidates:
        print("[INFO] 近期论文均已完成 AI 评分与速览，本次无需调用 API。")
        return

    print(f"[INFO] 正在使用 {LLM_MODEL} 为 {len(candidates)} 篇近期论文生成智能评分与中文三行速览...")
    done = 0
    for p in candidates:
        abs_snippet = (p.get("abstract") or "")[:1600] or "暂无公开摘要（请仅基于期刊、标题与研究主题谨慎判断，勿编造未提供的数据细节）"
        user_msg = (
            f"来源：{p['journal']}（级别：{p['tier']}，语言：{p['lang']}）\n"
            f"发表日期：{p.get('publication_date') or '未知'}\n"
            f"标题：{p['title']}\n"
            f"摘要：{abs_snippet}"
        )
        parsed = call_llm_json(user_msg)
        if not parsed:
            continue
        if parsed.get("__abort__"):
            break

        if p["lang"] != "CN" and parsed.get("cn_title"):
            p["cn_title"] = clean_text(str(parsed["cn_title"]))

        try:
            score = int(parsed.get("score", 3))
            p["ai_score"] = max(1, min(5, score))
        except Exception:
            p["ai_score"] = 3

        direction = str(parsed.get("direction", "")).strip()
        if direction in DIRECTIONS:
            p["direction"] = direction

        if parsed.get("reason"):
            p["ai_reason"] = clean_text(str(parsed["reason"]))[:100]

        if parsed.get("summary_3lines"):
            p["summary_3lines"] = str(parsed["summary_3lines"]).strip()

        method_tags = parsed.get("method_tags")
        if isinstance(method_tags, list) and method_tags:
            p["tags"] = [clean_text(str(t)) for t in method_tags if clean_text(str(t))][:4]

        done += 1
        time.sleep(0.15)

    print(f"[INFO] 本轮 AI 智能评分与速览完成：{done} / {len(candidates)} 篇。")


# ============================================================
# 主流程
# ============================================================
def main() -> None:
    now_cn = datetime.now(timezone(timedelta(hours=8)))
    today_str = now_cn.strftime("%Y-%m-%d")
    en_from_date = (now_cn - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    cn_from_date = (now_cn - timedelta(days=CN_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    wp_from_date = (now_cn - timedelta(days=WP_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    cutoff_date = (now_cn - timedelta(days=ARCHIVE_KEEP_DAYS)).strftime("%Y-%m-%d")
    cn_cutoff_date = (now_cn - timedelta(days=CN_LOOKBACK_DAYS)).strftime("%Y-%m-%d")

    journals = load_journals()
    en_journals = [j for j in journals if j["lang"] == "EN"]
    cn_journals = [j for j in journals if j["lang"] == "CN"]

    en_issn_map = {normalize_issn(j["issn"]): j for j in en_journals}
    cn_issn_map = {normalize_issn(j["issn"]): j for j in cn_journals}

    existing = load_existing_papers()

    # 1. 英文 50 刊：OpenAlex + Crossref 兜底
    fetched_en_oa = fetch_from_openalex(en_journals, en_from_date, en_issn_map, label="EN")
    hit_en_issns = {p["issn"] for p in fetched_en_oa}
    fetched_en_cr = fetch_from_crossref(en_journals, en_from_date, hit_en_issns)

    # 2. 中文 10 刊：官网直采 + OpenAlex 宽窗口兜底
    fetched_cn_web = fetch_cn_journals_direct(cn_journals, today_str)
    fetched_cn_oa = fetch_from_openalex(cn_journals, cn_from_date, cn_issn_map, label="CN")

    # 3. 顶级 Working Papers（NBER / CEPR / IZA）
    fetched_wp = fetch_working_papers(wp_from_date, today_str)

    # 合并去重（保留已有 AI 评分与首次发现日期）
    merged: Dict[str, Dict[str, Any]] = dict(existing)
    new_count = 0

    for item in fetched_en_oa + fetched_en_cr + fetched_cn_web + fetched_cn_oa + fetched_wp:
        pid = item["id"]
        if pid in merged:
            old = merged[pid]
            if not old.get("abstract") and item.get("abstract"):
                old["abstract"] = item["abstract"]
            if not old.get("oa_url") and item.get("oa_url"):
                old["oa_url"] = item["oa_url"]
            if not old.get("authors") and item.get("authors"):
                old["authors"] = item["authors"]
            if not old.get("direction"):
                old["direction"] = item.get("direction", "其他经济学")
            if item.get("publication_date") and item["publication_date"] > old.get("publication_date", ""):
                old["publication_date"] = item["publication_date"]
        else:
            item["fetched_date"] = today_str
            merged[pid] = item
            new_count += 1

    all_papers = []
    for p in merged.values():
        keep_floor = cn_cutoff_date if p.get("lang") == "CN" else cutoff_date
        if (p.get("publication_date") or today_str) < keep_floor:
            continue
        if not p.get("direction"):
            d, t = fallback_classify(p.get("title", ""), p.get("abstract", ""))
            p["direction"] = d
            if not p.get("tags"):
                p["tags"] = t
        p.setdefault("ai_score", 0)
        p.setdefault("ai_reason", "")
        p.setdefault("summary_3lines", "")
        all_papers.append(p)

    # 4. 为近 21 天缺摘要论文走 Semantic Scholar 免费补抓
    recent_floor = (now_cn - timedelta(days=21)).strftime("%Y-%m-%d")
    recent_missing = [p for p in all_papers if (p.get("publication_date") or "") >= recent_floor and not p.get("abstract") and p.get("doi")]
    backfill_missing_abstracts_s2(recent_missing)

    # 5. DeepSeek 智能评分与中文三行速览
    enrich_with_llm(all_papers, today_str)

    all_papers.sort(
        key=lambda x: (x.get("publication_date") or "", x.get("ai_score", 0), x.get("fetched_date") or "", x.get("title") or ""),
        reverse=True,
    )
    all_papers = all_papers[:MAX_ARCHIVE_PAPERS]

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    output = {
        "last_updated": now_cn.strftime("%Y-%m-%d %H:%M UTC+8"),
        "today_new_count": new_count,
        "paper_count": len(all_papers),
        "journal_count": len(journals),
        "lookback_days": LOOKBACK_DAYS,
        "ai_enabled": bool(LLM_API_KEY),
        "ai_scored_count": sum(1 for p in all_papers if p.get("ai_score", 0) > 0),
        "directions": DIRECTIONS,
        "journals": journals,
        "papers": all_papers,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    cn_cnt = sum(1 for p in all_papers if p.get("lang") == "CN")
    wp_cnt = sum(1 for p in all_papers if p.get("lang") == "WP")
    en_cnt = sum(1 for p in all_papers if p.get("lang") == "EN")
    print(f"[DONE] 更新完成：总计 {len(all_papers)} 篇（英文 {en_cnt} / 中文 {cn_cnt} / WP {wp_cnt}，本次新增 {new_count} 篇）。")


if __name__ == "__main__":
    main()
