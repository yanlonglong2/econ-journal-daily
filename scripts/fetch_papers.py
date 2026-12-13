#!/usr/bin/env python3
"""
Econ Journal Daily — 每日权威经济学期刊论文自动抓取脚本
数据源：
1. OpenAlex API（主力：一次批量按 ISSN 查询，含完整摘要、作者与开放获取链接）
2. Crossref API（兜底：当 OpenAlex 限流或部分期刊未及时同步时自动补抓）
3. 可选 AI 中文三行速览：在 GitHub Secrets 中配置 LLM_API_KEY 即可启用（支持 DeepSeek / 通义 / OpenAI 兼容接口）
"""

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent
JOURNALS_FILE = ROOT / "journals.json"
DATA_FILE = ROOT / "data" / "papers.json"

OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "econ-daily@example.com").strip()
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "45"))
ARCHIVE_KEEP_DAYS = int(os.getenv("ARCHIVE_KEEP_DAYS", "120"))
MAX_ARCHIVE_PAPERS = int(os.getenv("MAX_ARCHIVE_PAPERS", "2000"))

# 可选 AI 速览配置（不填则 0 费用纯原摘要模式）
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-chat").strip()
MAX_AI_PER_RUN = int(os.getenv("MAX_AI_PER_RUN", "40"))

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": f"EconJournalDaily/1.0 (mailto:{CONTACT_EMAIL})"
})

# 轻量级关键词自动标签（零成本本地运行）
TOPIC_RULES = {
    "因果识别": ["difference-in-differences", "instrumental variable", "regression discontinuity", "natural experiment", "causal", "event study", "shift-share", "bartik", "双重差分", "工具变量", "断点回归", "准自然实验", "因果"],
    "环境与气候": ["climate", "temperature", "heat", "weather", "pollution", "carbon", "emission", "green", "environment", "energy", "气候", "极端天气", "高温", "排污", "碳排放", "绿色", "环境规制", "能源"],
    "公共与财税": ["tax", "fiscal", "public", "subsidy", "welfare", "government", "invoice", "vat", "debt", "财政", "税收", "发票", "补贴", "地方债", "政府", "公共"],
    "劳动与人口": ["labor", "labour", "wage", "employment", "unemployment", "education", "human capital", "fertility", "migration", "gender", "inequality", "income", "劳动", "就业", "工资", "人力资本", "生育", "迁移", "收入差距", "共同富裕"],
    "创新与产业": ["innovation", "patent", "r&d", "firm", "productivity", "tfp", "competition", "antitrust", "digital", "ai", "automation", "创新", "专利", "全要素生产率", "数字化", "人工智能", "企业", "产业"],
    "金融与宏观": ["monetary", "inflation", "bank", "credit", "asset", "stock", "interest rate", "macro", "business cycle", "exchange rate", "货币", "通胀", "银行", "信贷", "金融", "宏观", "利率", "汇率"],
    "贸易与发展": ["trade", "tariff", "export", "import", "fdi", "global value", "rural", "agriculture", "poverty", "development", "贸易", "关税", "出口", "农业", "农村", "乡村振兴", "脱贫", "发展"],
    "历史与制度": ["historical", "history", "colonial", "institution", "war", "reform", "culture", "历史", "制度", "改革", "文化", "冲击"],
    "计量与理论": ["estimator", "econometric", "inference", "identification", "equilibrium", "mechanism design", "game", "auction", "计量", "估计量", "均衡", "博弈", "机制设计"],
}


def reconstruct_abstract(inverted_index: Optional[Dict[str, List[int]]]) -> str:
    """将 OpenAlex 的倒排索引还原为正常可读摘要。"""
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    pos_word: Dict[int, str] = {}
    for word, positions in inverted_index.items():
        for pos in positions:
            pos_word[pos] = word
    if not pos_word:
        return ""
    text = " ".join(pos_word[i] for i in sorted(pos_word.keys()))
    return clean_text(text)


def clean_text(text: Optional[str]) -> str:
    if not text:
        return ""
    # 去除 JATS XML 标签（Crossref 摘要常见）
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_issn(issn: str) -> str:
    return re.sub(r"[^0-9Xx]", "", issn).upper()


def extract_tags(title: str, abstract: str) -> List[str]:
    blob = f"{title} {abstract}".lower()
    matched = []
    for tag, keywords in TOPIC_RULES.items():
        if any(kw in blob for kw in keywords):
            matched.append(tag)
    return matched[:4]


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


def make_paper_id(doi: str, title: str, journal_short: str) -> str:
    if doi:
        clean_doi = doi.lower().replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
        return f"doi:{clean_doi}"
    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", title.lower())[:64]
    return f"title:{journal_short.lower()}:{slug}"


def is_junk_item(title: str) -> bool:
    """过滤期刊封面、目录、勘误、编委会名单等非正文条目。"""
    if not title or len(title.strip()) < 4:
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
    ]
    return any(re.search(pat, t) for pat in junk_patterns)


def fetch_from_openalex(
    journals: List[Dict[str, Any]],
    from_date: str,
    issn_map: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    chunk_size = 15  # 60 本期刊仅需 4 批次请求

    for idx in range(0, len(journals), chunk_size):
        chunk = journals[idx : idx + chunk_size]
        issn_filter = "|".join(j["issn"] for j in chunk)
        cursor = "*"
        pages = 0

        while cursor and pages < 5:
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
                if resp.status_code in (403, 429):
                    print(f"[WARN] OpenAlex 限流或鉴权受限 (HTTP {resp.status_code})，将跳过当前批次并交由 Crossref 兜底。")
                    break
                resp.raise_for_status()
                data = resp.json()
            except Exception as exc:
                print(f"[WARN] OpenAlex 批次 {idx // chunk_size + 1} 请求异常: {exc}")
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

                pid = make_paper_id(doi, title, matched_journal["short"])
                results.append({
                    "id": pid,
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
                    "tags": extract_tags(title, abstract),
                    "source": "OpenAlex",
                })

            next_cursor = (data.get("meta") or {}).get("next_cursor")
            if not next_cursor or len(works) < 100:
                break
            cursor = next_cursor
            pages += 1
            time.sleep(0.25)

    print(f"[INFO] OpenAlex 共抓取 {len(results)} 篇论文。")
    return results


def fetch_from_crossref(
    journals: List[Dict[str, Any]],
    from_date: str,
    existing_journals_with_hits: set,
) -> List[Dict[str, Any]]:
    """Crossref 免费兜底接口：针对 OpenAlex 未命中的期刊补充抓取最新发表记录。"""
    results: List[Dict[str, Any]] = []
    targets = [j for j in journals if j["issn"] not in existing_journals_with_hits]
    if not targets:
        return results

    print(f"[INFO] 使用 Crossref 为 {len(targets)} 本期刊进行兜底补充抓取...")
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

            # 提取发表日期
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
            pid = make_paper_id(doi, title, j["short"])

            results.append({
                "id": pid,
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
                "tags": extract_tags(title, abstract),
                "source": "Crossref",
            })
        time.sleep(0.15)

    print(f"[INFO] Crossref 补充抓取 {len(results)} 篇论文。")
    return results


def enrich_with_llm(papers: List[Dict[str, Any]]) -> None:
    """可选：若配置了 LLM_API_KEY，则为尚无速览的新论文生成中文标题与三行速览。"""
    if not LLM_API_KEY:
        print("[INFO] 未配置 LLM_API_KEY，跳过 AI 摘要生成（纯免费原生模式）。")
        return

    candidates = [p for p in papers if not p.get("summary_3lines") and (p.get("abstract") or p.get("lang") == "EN")]
    candidates = candidates[:MAX_AI_PER_RUN]
    if not candidates:
        return

    print(f"[INFO] 正在为 {len(candidates)} 篇新论文生成 AI 中文速览...")
    endpoint = f"{LLM_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
    }

    for p in candidates:
        prompt = (
            "你是经济学博士生学术助手。请基于以下论文信息，严格返回 JSON 对象（不要包含 Markdown 代码块）：\n"
            '{"cn_title": "中文标题（若原文已是中文则留空）", "summary_3lines": "用极简中文写3行速览，格式为：问题：...\\n方法：...\\n结论：...（如无摘要则仅根据标题简要概括研究主题）"}\n\n'
            f"期刊：{p['journal']} ({p['tier']})\n"
            f"标题：{p['title']}\n"
            f"摘要：{p.get('abstract') or '暂无摘要'}"
        )
        payload = {
            "model": LLM_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }
        try:
            resp = SESSION.post(endpoint, headers=headers, json=payload, timeout=30)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"].strip()
            content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.DOTALL)
            parsed = json.loads(content)
            if p["lang"] == "EN" and parsed.get("cn_title"):
                p["cn_title"] = str(parsed["cn_title"]).strip()
            if parsed.get("summary_3lines"):
                p["summary_3lines"] = str(parsed["summary_3lines"]).strip()
        except Exception as exc:
            print(f"[WARN] AI 速览生成跳过 ({p['title'][:30]}...): {exc}")
        time.sleep(0.2)


def main() -> None:
    now_cn = datetime.now(timezone(timedelta(hours=8)))
    from_date = (now_cn - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    cutoff_date = (now_cn - timedelta(days=ARCHIVE_KEEP_DAYS)).strftime("%Y-%m-%d")
    today_str = now_cn.strftime("%Y-%m-%d")

    journals = load_journals()
    issn_map = {normalize_issn(j["issn"]): j for j in journals}
    existing = load_existing_papers()

    fetched_oa = fetch_from_openalex(journals, from_date, issn_map)
    hit_issns = {p["issn"] for p in fetched_oa}
    fetched_cr = fetch_from_crossref(journals, from_date, hit_issns)

    merged: Dict[str, Dict[str, Any]] = dict(existing)
    new_count = 0

    for item in fetched_oa + fetched_cr:
        pid = item["id"]
        if pid in merged:
            # 保留已有 AI 速览和首次发现日期，补全之前缺失的摘要或链接
            old = merged[pid]
            if not old.get("abstract") and item.get("abstract"):
                old["abstract"] = item["abstract"]
                old["tags"] = extract_tags(old["title"], old["abstract"])
            if not old.get("oa_url") and item.get("oa_url"):
                old["oa_url"] = item["oa_url"]
            if item.get("publication_date") and item["publication_date"] > old.get("publication_date", ""):
                old["publication_date"] = item["publication_date"]
        else:
            item["fetched_date"] = today_str
            merged[pid] = item
            new_count += 1

    # 过滤超期归档并按发表日期倒序排序
    all_papers = [
        p for p in merged.values()
        if (p.get("publication_date") or today_str) >= cutoff_date
    ]
    all_papers.sort(
        key=lambda x: (x.get("publication_date") or "", x.get("fetched_date") or "", x.get("title") or ""),
        reverse=True,
    )
    all_papers = all_papers[:MAX_ARCHIVE_PAPERS]

    # 可选 AI 速览
    enrich_with_llm(all_papers)

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    output = {
        "last_updated": now_cn.strftime("%Y-%m-%d %H:%M UTC+8"),
        "today_new_count": new_count,
        "paper_count": len(all_papers),
        "journal_count": len(journals),
        "lookback_days": LOOKBACK_DAYS,
        "ai_enabled": bool(LLM_API_KEY),
        "journals": journals,
        "papers": all_papers,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"[DONE] 更新完成：总计 {len(all_papers)} 篇（本次新增 {new_count} 篇），已写入 {DATA_FILE}")


if __name__ == "__main__":
    main()
