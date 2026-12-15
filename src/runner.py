"""主入口：加载 Inoreader OPML / YAML 配置、抓取、总结、保存"""

import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from src.fetchers import (
    fetch_rss,
    fetch_email,
    fetch_gmail,
    fetch_youtube,
    fetch_youtube_transcript,
    fetch_twitter,
    fetch_follow_builders_x,
    fetch_follow_builders_podcasts,
    RawItem,
)
from src.summarize import summarize


DEFAULT_OPML_PATH = "data/inoreader.opml"


def load_config(config_path: str = "sources.yaml") -> dict:
    """加载 sources.yaml，保留 language、telegram 等顶层配置。"""
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(
            f"找不到配置文件：{config_path}。请确认项目根目录中存在该文件。"
        )

    with path.open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    if not isinstance(config, dict):
        raise ValueError(f"{config_path} 格式错误：YAML 顶层必须是字典。")

    return config


def load_opml_sources(opml_path: str = DEFAULT_OPML_PATH) -> list[dict]:
    """
    从 Inoreader 导出的 OPML 文件读取 RSS 订阅。

    每个来源包含：
      type: rss
      name: 订阅名称
      url: RSS 地址
      folder: Inoreader 文件夹名称（根目录订阅为“根目录”）
    """
    path = Path(opml_path)
    if not path.exists():
        raise FileNotFoundError(f"找不到 OPML 文件：{opml_path}")

    try:
        tree = ET.parse(path)
    except ET.ParseError as exc:
        raise ValueError(f"OPML 文件 XML 格式错误：{exc}") from exc

    root = tree.getroot()
    body = root.find("body")
    if body is None:
        raise ValueError("OPML 文件缺少 body 节点，无法读取订阅。")

    sources: list[dict] = []

    def walk(outline, folder: str = "根目录") -> None:
        for item in outline.findall("outline"):
            xml_url = (item.get("xmlUrl") or "").strip()
            title = (
                item.get("title")
                or item.get("text")
                or item.get("htmlUrl")
                or "未命名订阅"
            ).strip()

            if xml_url:
                sources.append(
                    {
                        "type": "rss",
                        "name": title,
                        "url": xml_url,
                        "folder": folder,
                    }
                )
                # 兼容少数同时包含 xmlUrl 和子 outline 的 OPML 结构
                if item.findall("outline"):
                    walk(item, folder)
            else:
                folder_name = (
                    item.get("title") or item.get("text") or ""
                ).strip()
                next_folder = (
                    f"{folder}/{folder_name}"
                    if folder != "根目录" and folder_name
                    else folder_name or folder
                )
                if item.findall("outline"):
                    walk(item, next_folder)

    walk(body)

    if not sources:
        raise ValueError(
            f"OPML 文件中没有找到 RSS 订阅：{opml_path}。"
            "为避免意外使用空来源列表，程序已停止。"
        )

    # 防止同一 RSS 地址重复进入抓取队列；保留第一次出现的名称和文件夹。
    unique_sources: list[dict] = []
    seen_urls: set[str] = set()
    for source in sources:
        url = source["url"]
        if url not in seen_urls:
            seen_urls.add(url)
            unique_sources.append(source)

    return unique_sources


def load_sources(
    config_path: str = "sources.yaml",
    opml_path: str | None = None,
) -> list[dict]:
    """
    加载抓取来源。

    默认优先使用 data/inoreader.opml 中的 RSS 来源；
    sources.yaml 中的非 RSS 来源（例如 X、播客、YouTube）继续保留。

    如果 OPML 文件不存在，则回退到 sources.yaml 中原有的全部来源，
    以保持旧配置的兼容性。
    """
    config = load_config(config_path)
    yaml_sources = config.get("sources", [])

    if not isinstance(yaml_sources, list):
        raise ValueError("sources.yaml 中的 sources 必须是列表。")

    configured_opml = opml_path or config.get("opml_path", DEFAULT_OPML_PATH)
    if not configured_opml:  # 显式设为 null 时只使用 YAML。
        return yaml_sources
    opml_file = Path(configured_opml)

    if opml_file.exists():
        opml_sources = load_opml_sources(str(opml_file))
        non_rss_sources = [
            source
            for source in yaml_sources
            if source.get("type", "rss") != "rss"
        ]
        combined_sources = opml_sources + non_rss_sources

        print(
            f"[来源配置] 使用 Inoreader OPML：{len(opml_sources)} 个 RSS；"
            f"保留 YAML 中 {len(non_rss_sources)} 个非 RSS 来源。"
        )
        return combined_sources

    print(
        f"[警告] 未找到 OPML 文件 {configured_opml}，"
        "暂时使用 sources.yaml 中的来源。"
    )
    return yaml_sources


def fetch_all(
    sources: list[dict],
    global_max_entries: int = 3,
    global_max_age_days: int = 30,
) -> list[RawItem]:
    """根据配置抓取所有来源。

    global_max_entries：全局每个来源最多抓取条数。
    global_max_age_days：全局文章最大年龄（天）。
    """
    items: list[RawItem] = []

    for src in sources:
        stype = src.get("type", "rss")
        name = src.get("name", "未命名")
        before = len(items)

        if stype == "rss":
            url = src.get("url")
            if not url:
                items.append(
                    RawItem(
                        source_name=name,
                        source_type="rss",
                        title="[配置错误]",
                        content="缺少 url",
                        link=None,
                    )
                )
                continue

            items.extend(
                fetch_rss(
                    url,
                    name,
                    max_entries=min(
                        src.get("max_entries", 3), global_max_entries
                    ),
                    fetch_fulltext=src.get("fetch_fulltext", False),
                    fulltext_chars=src.get("fulltext_chars", 8000),
                    max_age_days=src.get(
                        "max_age_days", global_max_age_days
                    ),
                )
            )

        elif stype == "email":
            if not all(
                src.get(key) for key in ("imap_server", "email", "password")
            ):
                items.append(
                    RawItem(
                        source_name=name,
                        source_type="email",
                        title="[配置错误]",
                        content="缺少 imap_server/email/password",
                        link=None,
                    )
                )
                continue

            items.extend(
                fetch_email(
                    imap_server=src["imap_server"],
                    email=src["email"],
                    password=src["password"],
                    source_name=name,
                    folder=src.get("folder", "INBOX"),
                    search_from=src.get("search_from"),
                    max_emails=src.get("max_emails", 5),
                )
            )

        elif stype == "youtube":
            url = src.get("url")
            if not url:
                items.append(
                    RawItem(
                        source_name=name,
                        source_type="youtube",
                        title="[配置错误]",
                        content="缺少 url",
                        link=None,
                    )
                )
                continue

            items.extend(
                fetch_youtube(
                    url,
                    name,
                    max_entries=src.get("max_entries", 3),
                    languages=src.get(
                        "languages", ["zh-Hans", "zh", "en"]
                    ),
                )
            )

        elif stype == "twitter":
            cookies_path = src.get("cookies_path") or os.environ.get(
                "TWITTER_COOKIES_PATH", "twitter_cookies.json"
            )
            items.extend(
                fetch_twitter(
                    cookies_path=cookies_path,
                    source_name=name,
                    usernames=src.get("usernames", []),
                    max_tweets=src.get("max_tweets", 20),
                )
            )

        elif stype == "gmail":
            items.extend(
                fetch_gmail(
                    source_name=name,
                    credentials_json=src.get("credentials_json"),
                    query=src.get("query", "is:unread"),
                    max_emails=src.get("max_emails", 5),
                )
            )

        elif stype == "follow_builders_x":
            items.extend(
                fetch_follow_builders_x(
                    max_tweets_per_person=src.get(
                        "max_tweets_per_person", 3
                    )
                )
            )

        elif stype == "follow_builders_podcasts":
            items.extend(
                fetch_follow_builders_podcasts(
                    max_episodes=src.get("max_episodes", 3),
                    transcript_chars=src.get("transcript_chars", 15000),
                )
            )

        elif stype == "youtube_transcript":
            items.extend(
                fetch_youtube_transcript(
                    source_name=name,
                    channel_handle=src.get("channel_handle"),
                    playlist_id=src.get("playlist_id"),
                    lookback_hours=src.get("lookback_hours", 72),
                )
            )

        else:
            items.append(
                RawItem(
                    source_name=name,
                    source_type=stype,
                    title="[配置错误]",
                    content=f"不支持的来源类型：{stype}",
                    link=None,
                )
            )
            continue

        # 如果该来源没有新增内容，添加“暂无更新”占位项。
        if len(items) == before:
            items.append(
                RawItem(
                    source_name=name,
                    source_type=stype,
                    title="暂无更新",
                    content="该来源今日无新内容（已抓取但无符合条件的条目）",
                    link=None,
                )
            )

    return items


def run(
    config_path: str = "sources.yaml",
    output_dir: str = "summaries",
    api_key: str | None = None,
) -> str:
    """完整流程：抓取 → 总结 → 保存 → 按配置推送。"""
    from datetime import datetime

    config = load_config(config_path)
    sources = load_sources(config_path)
    language = config.get("language", "zh")  # zh | en | bilingual
    global_max_entries = config.get("max_entries", 3)
    global_max_age_days = config.get("max_age_days", 30)

    print(f"[来源配置] 本次共启用 {len(sources)} 个来源。")

    items = fetch_all(
        sources,
        global_max_entries=global_max_entries,
        global_max_age_days=global_max_age_days,
    )
    print(f"共抓取 {len(items)} 条内容")

    # 过滤错误项，避免错误信息进入摘要。
    valid_items = [
        item
        for item in items
        if not (item.title.startswith("[") and item.title.endswith("]"))
    ]
    error_items = [item for item in items if item not in valid_items]

    if error_items:
        print(f"[警告] 跳过 {len(error_items)} 个抓取失败的条目：")
        for item in error_items:
            print(
                f"  - {item.source_name} {item.title}: {item.content}"
            )

    # 将“暂无更新”排到末尾，让有内容的来源优先显示。
    valid_items.sort(key=lambda item: item.title == "暂无更新")

    if not valid_items:
        raise RuntimeError(
            "没有获得可用于总结的内容。请检查 RSS 抓取结果和来源配置。"
        )

    summary_text = summarize(
        valid_items,
        api_key=api_key,
        language=language,
    )

    output_mode = os.environ.get(
        "OUTPUT_MODE", "markdown"
    )  # notion | markdown | both
    today = datetime.now().strftime("%Y-%m-%d")
    results = []

    if output_mode in ("markdown", "both"):
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        out_path = Path(output_dir) / f"{today}.md"
        title_map = {
            "zh": "每日摘要",
            "en": "Daily Summary",
            "bilingual": "每日情报简报 / Intelligence Brief",
        }
        title = title_map.get(language, "每日摘要")

        with out_path.open("w", encoding="utf-8") as f:
            f.write(f"# {title} {today}\n\n")
            f.write(summary_text)

        results.append(f"Markdown: {out_path}")

    if output_mode in ("notion", "both"):
        from src.notion_writer import write_to_notion

        try:
            notion_url = write_to_notion(summary_text)
            results.append(f"Notion: {notion_url}")
        except Exception as exc:
            print(f"Notion 写入失败: {exc}")
            if output_mode == "notion":
                Path(output_dir).mkdir(parents=True, exist_ok=True)
                out_path = Path(output_dir) / f"{today}.md"
                with out_path.open("w", encoding="utf-8") as f:
                    f.write(summary_text)
                results.append(f"Markdown (fallback): {out_path}")

    # 推送到 Telegram（仅在配置了凭据时执行）。
    tg_cfg = config.get("telegram", {})
    tg_token = tg_cfg.get("bot_token") or os.environ.get(
        "TELEGRAM_BOT_TOKEN"
    )
    tg_chat = tg_cfg.get("chat_id") or os.environ.get(
        "TELEGRAM_CHAT_ID"
    )

    if tg_token and tg_chat:
        try:
            from src.telegram_notifier import send_to_telegram

            n_msgs = send_to_telegram(
                summary_text,
                bot_token=tg_token,
                chat_id=str(tg_chat),
                date=today,
            )
            print(f"Telegram 已发送 {n_msgs} 条消息")
            results.append(f"Telegram: {n_msgs} 条消息")
        except Exception as exc:
            print(f"[警告] Telegram 推送失败: {exc}")

    # 发送邮件（仅在配置了凭据时执行）。
    email_user = os.environ.get("EMAIL_USER")
    email_password = os.environ.get("EMAIL_PASSWORD")
    email_to = os.environ.get("EMAIL_TO") or email_user

    if email_user and email_password:
        try:
            from src.email_sender import send_email

            send_email(
                summary_text,
                date=today,
                smtp_user=email_user,
                smtp_password=email_password,
                to_address=email_to,
                language=language,
            )
            print(f"邮件已发送至 {email_to}")
            results.append(f"Email: {email_to}")
        except Exception as exc:
            raise RuntimeError("邮件发送失败") from exc

    return "\n".join(results)


if __name__ == "__main__":
    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        print("请设置环境变量 GEMINI_API_KEY")
        sys.exit(1)

    output = run(api_key=api_key)
    print(f"完成！\n{output}")
