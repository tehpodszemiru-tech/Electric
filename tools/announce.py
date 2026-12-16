#!/usr/bin/env python3
"""Публикует статьи блога в Telegram-канал и сообщество VK.

Один пост на площадку: текст из `_blog/posts/<slug>.md`, при необходимости сжимается
под лимит. Полная версия — только на сайте. Настройки: `_blog/announce/<slug>.json`.

Секреты: TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL_ID, VK_GROUP_TOKEN, VK_GROUP_ID.
VK получает текстовый пост; фото после проверки добавляется вручную в интерфейсе VK.
Формат VK: заголовок, абзацы, списки/врезки, ссылка на статью, затем хештеги.
DRY_RUN=1 — без отправки.
Журнал хранит подтверждённый статус и версию доставки отдельно для каждого канала.
Сохранённые ID остаются справочными и не используются для решения, отправлять ли пост.
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from build_blog import abs_url, parse_post  # noqa: E402

ANN_DIR = ROOT / "_blog" / "announce"
POSTS_DIR = ROOT / "_blog" / "posts"
POSTED = ANN_DIR / "posted.json"
SITE = "https://electric.vim-scrum.ru"
DRY = os.environ.get("DRY_RUN") == "1"
TG_LIMIT = 4096
VK_LIMIT = 16300


def http(url, data=None, timeout=60, headers=None):
    h = {"User-Agent": "vim-blog-announce/1.0"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        ctype = r.headers.get("Content-Type", "")
        return r.status, body, ctype


def http_status(url, data=None, timeout=60, headers=None):
    status, _body, _ctype = http(url, data, timeout, headers)
    return status


def wait_live(url, minutes=12):
    if DRY:
        return True
    for _ in range(minutes * 4):
        try:
            if http_status(url, timeout=10) == 200:
                return True
        except Exception:
            pass
        time.sleep(15)
    return False


def _md_link_tg(m):
    label, url = m.group(1), m.group(2)
    if url.startswith("/"):
        url = abs_url(url)
    return f'<a href="{html.escape(url, quote=True)}">{html.escape(label, quote=False)}</a>'


def _md_inline_tg(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"<i>\1</i>", text)
    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _md_link_tg, text)


def _md_inline_vk(text: str) -> str:
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"\1", text)

    def link(m):
        label, url = m.group(1), m.group(2)
        if url.startswith("/"):
            url = abs_url(url)
        return f"{label} ({url})"

    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, text)


def _table_to_lines(rows) -> str:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    if len(cells) < 2:
        return ""
    head, body = cells[0], cells[2:]
    return "\n".join(
        " · ".join(f"{a} — {b}" for a, b in zip(head, r))
        for r in body
        if len(r) >= len(head)
    )


def _body_lines(body_md: str, *, include_image_captions: bool) -> list[str]:
    """Убирает Markdown изображений и при необходимости сохраняет подписи."""
    out = []
    for line in body_md.replace("\r\n", "\n").split("\n"):
        if m := re.match(r"^!\[([^\]]*)\]\(([^)\s]+)\)\s*$", line.strip()):
            alt = m.group(1).strip()
            if include_image_captions and alt:
                out.append(f"📷 {alt}")
            else:
                out.append("")
            continue
        out.append(line)
    return out


def _paragraphs(lines: list[str]) -> list[str]:
    paras, buf = [], []
    for line in lines:
        if not line.strip():
            if buf:
                paras.append("\n".join(buf).strip())
                buf = []
            continue
        if line.lstrip().startswith("|") and buf and buf[-1].lstrip().startswith("|"):
            buf.append(line)
            continue
        if buf and buf[-1].lstrip().startswith("|") and not line.lstrip().startswith("|"):
            paras.append("\n".join(buf).strip())
            buf = [line]
            continue
        buf.append(line)
    if buf:
        paras.append("\n".join(buf).strip())
    return [p for p in paras if p]


def _para_to_tg(para: str) -> str:
    if para.lstrip().startswith("|"):
        return _md_inline_tg(_table_to_lines(para.split("\n")))
    if m := re.match(r"^(#{2,4})\s+(.*)", para):
        return f"<b>{_md_inline_tg(m.group(2))}</b>"
    if para.startswith(">"):
        q = "\n".join(ln.lstrip("> ").strip() for ln in para.split("\n"))
        return f"<i>{_md_inline_tg(q)}</i>"
    if re.match(r"^[-*]\s+", para) or (
        "\n" in para and all(re.match(r"^[-*]\s+", ln) for ln in para.split("\n"))
    ):
        items = re.findall(r"(?m)^[-*]\s+(.*)", para)
        return "\n".join(f"• {_md_inline_tg(t)}" for t in items)
    if re.match(r"^\d+[.)]\s+", para):
        items = re.findall(r"(?m)^\d+[.)]\s+(.*)", para)
        return "\n".join(f"{n + 1}. {_md_inline_tg(t)}" for n, t in enumerate(items))
    return _md_inline_tg(para.replace("\n", " "))


def _para_to_vk(para: str) -> str:
    if para.lstrip().startswith("|"):
        return _table_to_lines(para.split("\n"))
    if m := re.match(r"^(#{2,4})\s+(.*)", para):
        return _md_inline_vk(m.group(2))
    if para.startswith(">"):
        q = "\n".join(ln.lstrip("> ").strip() for ln in para.split("\n"))
        return f"💡 {_md_inline_vk(q)}"
    if re.match(r"^[-*]\s+", para) or (
        "\n" in para and all(re.match(r"^[-*]\s+", ln) for ln in para.split("\n"))
    ):
        items = re.findall(r"(?m)^[-*]\s+(.*)", para)
        return "\n".join(f"— {_md_inline_vk(t)}" for t in items)
    if re.match(r"^\d+[.)]\s+", para):
        items = re.findall(r"(?m)^\d+[.)]\s+(.*)", para)
        return "\n".join(f"{n + 1}. {_md_inline_vk(t)}" for n, t in enumerate(items))
    return _md_inline_vk(para.replace("\n", " "))


def _fit_plain(text: str, limit: int, suffix: str) -> str:
    if len(text) <= limit:
        return text
    room = limit - len(suffix)
    if room < 200:
        return text[:limit]
    cut = text[:room].rfind("\n\n")
    if cut < room // 2:
        cut = text[:room].rfind("\n")
    if cut < room // 2:
        cut = room
    return text[:cut].rstrip() + suffix


def _fit_tg(html_text: str, limit: int, suffix_html: str) -> str:
    if len(html_text) <= limit:
        return html_text
    plain = re.sub(r"<[^>]+>", "", html_text)
    suffix_plain = re.sub(r"<[^>]+>", "", suffix_html)
    fitted = _fit_plain(plain, limit - len(suffix_html) - 20, "\n\n…")
    return f"<b>{html.escape(fitted.split(chr(10))[0][:120])}</b>\n\n" + suffix_html


def build_single_from_post(slug: str, ann: dict, link: str) -> tuple[str, str]:
    """Собирает HTML для Telegram и структурированный текстовый пост для VK."""
    post = parse_post(POSTS_DIR / f"{slug}.md")
    title = post["title"]
    tags = " ".join(ann.get("hashtags", []))
    suffix_vk = f"\n\nЧитать полностью: {link}"
    if tags:
        suffix_vk += f"\n\n{tags}"
    suffix_tg = f'\n\n<a href="{html.escape(link, quote=True)}">Читать полностью →</a>'

    tg_parts = [f"<b>{html.escape(title)}</b>"]
    for para in _paragraphs(_body_lines(post["body_md"], include_image_captions=True)):
        if tg := _para_to_tg(para):
            tg_parts.append(tg)

    vk_parts = [title, ""]
    for para in _paragraphs(_body_lines(post["body_md"], include_image_captions=False)):
        if vk := _para_to_vk(para):
            vk_parts.append(vk)

    tg_body = "\n\n".join(tg_parts)
    vk_body = "\n\n".join(vk_parts)

    while len("\n\n".join(tg_parts) + suffix_tg) > TG_LIMIT and len(tg_parts) > 2:
        tg_parts.pop(-1)
    while len("\n\n".join(vk_parts) + suffix_vk) > VK_LIMIT and len(vk_parts) > 2:
        vk_parts.pop(-1)
    tg_body = "\n\n".join(tg_parts)
    vk_body = "\n\n".join(vk_parts)
    tg_full = tg_body + suffix_tg
    vk_full = vk_body + suffix_vk

    if len(tg_full) > TG_LIMIT:
        tg_full = _fit_tg(tg_body, TG_LIMIT, suffix_tg)
    if len(vk_full) > VK_LIMIT:
        vk_full = _fit_plain(vk_body, VK_LIMIT, suffix_vk)

    return tg_full, vk_full


def effective_format(ann: dict) -> str:
    f = ann.get("format", "").strip().lower()
    if f in ("teaser", "single"):
        return f
    if f == "full":
        return "single"
    if ann.get("telegram", "").strip() and ann.get("vk", "").strip():
        return "teaser"
    return "single"


def publish_telegram_single(tg_html: str, link: str):
    token, chan = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHANNEL_ID")
    if not (token and chan):
        return "skip", None
    if DRY:
        print("[TG]", len(tg_html), "chars")
        return "dry", None
    data = urllib.parse.urlencode({
        "chat_id": chan,
        "text": tg_html,
        "parse_mode": "HTML",
        "link_preview_options": json.dumps({"url": link, "prefer_large_media": True}),
    }).encode()
    status, body, _ctype = http(f"https://api.telegram.org/bot{token}/sendMessage", data)
    res = json.loads(body)
    if not res.get("ok"):
        raise RuntimeError(f"Telegram sendMessage: {res}")
    return "ok", res["result"]["message_id"]


def edit_telegram_single(message_id: int, tg_html: str, link: str):
    token, chan = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHANNEL_ID")
    if not (token and chan):
        return "skip"
    if DRY:
        print(f"[TG edit] msg_id={message_id}", len(tg_html), "chars")
        return "dry"
    data = urllib.parse.urlencode({
        "chat_id": chan,
        "message_id": int(message_id),
        "text": tg_html,
        "parse_mode": "HTML",
        "link_preview_options": json.dumps({"url": link, "prefer_large_media": True}),
    }).encode()
    status, body, _ctype = http(f"https://api.telegram.org/bot{token}/editMessageText", data)
    res = json.loads(body)
    if not res.get("ok"):
        raise RuntimeError(f"Telegram editMessageText: {res}")
    return "ok"


def publish_telegram_teaser(text, link):
    token, chan = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHANNEL_ID")
    if not (token and chan):
        return "skip", None
    body = f"{text}\n\n" + f'<a href="{link}">Читать статью полностью →</a>'
    if len(body) > TG_LIMIT:
        body = _fit_tg(text, TG_LIMIT, f'\n\n<a href="{html.escape(link, quote=True)}">Читать полностью →</a>')
    if DRY:
        print("[TG teaser]", body[:200], "…")
        return "dry", None
    data = urllib.parse.urlencode({
        "chat_id": chan, "text": body, "parse_mode": "HTML",
        "link_preview_options": json.dumps({"url": link, "prefer_large_media": True}),
    }).encode()
    status, raw, _ctype = http(f"https://api.telegram.org/bot{token}/sendMessage", data)
    res = json.loads(raw)
    if not res.get("ok"):
        raise RuntimeError(f"Telegram sendMessage: {res}")
    return "ok", res["result"]["message_id"]


def edit_telegram_teaser(message_id: int, text, link):
    token, chan = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHANNEL_ID")
    if not (token and chan):
        return "skip"
    body = f"{text}\n\n" + f'<a href="{link}">Читать статью полностью →</a>'
    if len(body) > TG_LIMIT:
        body = _fit_tg(text, TG_LIMIT, f'\n\n<a href="{html.escape(link, quote=True)}">Читать полностью →</a>')
    if DRY:
        print(f"[TG teaser edit] msg_id={message_id}")
        return "dry"
    data = urllib.parse.urlencode({
        "chat_id": chan,
        "message_id": int(message_id),
        "text": body,
        "parse_mode": "HTML",
        "link_preview_options": json.dumps({"url": link, "prefer_large_media": True}),
    }).encode()
    status, raw, _ctype = http(f"https://api.telegram.org/bot{token}/editMessageText", data)
    res = json.loads(raw)
    if not res.get("ok"):
        raise RuntimeError(f"Telegram editMessageText: {res}")
    return "ok"


def _vk_api(method, params, token):
    params = dict(params, access_token=token, v="5.199")
    _status, raw, _ctype = http(
        f"https://api.vk.com/method/{method}",
        urllib.parse.urlencode(params).encode(),
    )
    res = json.loads(raw)
    if "error" in res:
        err = res["error"]
        raise RuntimeError(f"VK {method}: {err.get('error_msg')} ({err.get('error_code')})")
    return res["response"]


def _vk_group_ids():
    token, gid = os.environ.get("VK_GROUP_TOKEN"), os.environ.get("VK_GROUP_ID")
    if not (token and gid):
        return None, None
    return token, gid.lstrip("-")


def _vk_wall_post_id(response):
    if isinstance(response, int):
        return response
    if isinstance(response, dict):
        return response.get("post_id")
    return None


def _vk_post_wall(token, gid, message: str):
    """Публикует только текст; фото и его проверка остаются в интерфейсе VK."""
    response = _vk_api(
        "wall.post",
        {
            "owner_id": f"-{gid}",
            "from_group": 1,
            "message": message[:VK_LIMIT],
        },
        token,
    )
    post_id = _vk_wall_post_id(response)
    if post_id is None:
        raise RuntimeError(f"VK wall.post: неожиданный ответ {response!r}")
    return post_id


def publish_vk_single(vk_text: str):
    token, gid = _vk_group_ids()
    if not (token and gid):
        return "skip", None
    if DRY:
        print(f"[VK text-only] {len(vk_text)} chars; фото добавляется вручную")
        return "dry", None
    post_id = _vk_post_wall(token, gid, vk_text)
    return "ok", post_id


def publish_vk_teaser(text, link):
    token, gid = _vk_group_ids()
    if not (token and gid):
        return "skip", None
    msg = f"{text}\n\nЧитать полностью: {link}"
    if len(msg) > VK_LIMIT:
        msg = _fit_plain(text, VK_LIMIT, f"\n\nЧитать полностью: {link}")
    if DRY:
        print("[VK text-only teaser]", msg[:200], "…")
        return "dry", None
    post_id = _vk_post_wall(token, gid, msg)
    return "ok", post_id


def _want_social_version(ann: dict) -> int:
    return int(ann.get("social_version", 1))


def _channel_posted_version(done: dict, channel: str) -> int:
    """Версия доставки канала; старые записи "ok" считаются доставкой первой версии."""
    key = f"{channel}_social_version"
    if key in done:
        return int(done[key])
    if "social_version" in done:
        return int(done["social_version"])
    return 1 if done.get(channel) == "ok" else 0


def _channel_needs_publish(done: dict, channel: str, want: int) -> bool:
    return not (
        done.get(channel) == "ok"
        and _channel_posted_version(done, channel) >= want
    )


def main():
    posted = json.loads(POSTED.read_text(encoding="utf-8")) if POSTED.exists() else {}
    changed, failed = False, False
    raw_slugs = os.environ.get("ANNOUNCE_SLUGS")
    if raw_slugs is not None:
        selected_slugs = {slug.strip() for slug in raw_slugs.split(",") if slug.strip()}
    else:
        selected_slugs = None

    selected_channel = os.environ.get("ANNOUNCE_CHANNEL", "both").strip().lower()
    if selected_channel not in {"both", "telegram", "vk"}:
        print(f"Неизвестный ANNOUNCE_CHANNEL: {selected_channel}", file=sys.stderr)
        return 2
    channels = ("telegram", "vk") if selected_channel == "both" else (selected_channel,)

    for f in sorted(ANN_DIR.glob("*.json")):
        slug = f.stem
        if slug == "posted" or (selected_slugs is not None and slug not in selected_slugs):
            continue
        done = posted.setdefault(slug, {})
        ann = json.loads(f.read_text(encoding="utf-8"))
        want = _want_social_version(ann)
        pending_channels = [
            name for name in channels if _channel_needs_publish(done, name, want)
        ]
        if not pending_channels:
            continue

        link = f"{SITE}/blog/{slug}/"
        if not wait_live(link):
            print(f"{slug}: статья не открылась за отведённое время, пропуск", file=sys.stderr)
            failed = True
            continue

        fmt = effective_format(ann)
        tg_html, vk_text = None, None
        if fmt != "teaser":
            tg_html, vk_text = build_single_from_post(slug, ann, link)

        for name in pending_channels:
            vk_post_id = None
            try:
                if fmt == "teaser":
                    text = ann.get(name, "").strip()
                    if name == "vk":
                        tags = " ".join(ann.get("hashtags", []))
                        if tags:
                            text += f"\n\n{tags}"
                    if not text:
                        continue
                    if name == "telegram":
                        status, tg_msg_id = publish_telegram_teaser(text, link)
                        if status == "ok" and tg_msg_id:
                            done["telegram_message_id"] = tg_msg_id
                    else:
                        status, vk_post_id = publish_vk_teaser(text, link)
                elif name == "telegram":
                    status, tg_msg_id = publish_telegram_single(tg_html, link)
                    if status == "ok" and tg_msg_id:
                        done["telegram_message_id"] = tg_msg_id
                else:
                    status, vk_post_id = publish_vk_single(vk_text)
            except Exception as e:
                print(f"{slug}/{name}: ОШИБКА {e}", file=sys.stderr)
                failed = True
                continue
            if status == "ok":
                done[name] = "ok"
                done[f"{name}_social_version"] = want
                if name == "vk" and vk_post_id:
                    done["vk_post_id"] = vk_post_id
                changed = True
            print(f"{slug}/{name}: {status} (post)")

        if all(
            done.get(name) == "ok" and _channel_posted_version(done, name) >= want
            for name in ("telegram", "vk")
        ):
            done["social_version"] = want
            changed = True

    if changed and not DRY:
        POSTED.write_text(json.dumps(posted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
