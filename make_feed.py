#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PinLite: сборщик ленты из Pinterest (без токена и без логина).

Что делает:
  заходит на публичные "виджеты" Pinterest, забирает последние пины
  выбранных досок/аккаунтов и складывает их в feed.json.
  Картинки НЕ скачиваются: в ленте лежат прямые адреса i.pinimg.com,
  которые телефон открывает сам (по обычному http — Android 2.3 это умеет).

Запускать нужно ТАМ, где есть свободный интернет:
  • GitHub Actions (бесплатно, см. github_workflow_feed.yml),
  • домашний компьютер,
  • платный PythonAnywhere / VPS.
На бесплатном PythonAnywhere этот скрипт работать НЕ будет:
их бесплатные аккаунты пускают наружу только по "белому списку" сайтов,
а Pinterest в нём нет.

Использование:
    python3 make_feed.py                     # соберёт feed.json рядом с собой
    python3 make_feed.py --out feed.json
    python3 make_feed.py --selftest          # проверит результат
    python3 make_feed.py --https             # оставить https-адреса картинок

Источники задаются списком SOURCES ниже:
    "user/board"  — доска, например "pinterest/home-decor"
    "@user"       — последние пины аккаунта, например "@pinterest"
"""
import argparse
import html
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- настройки

# Доски и аккаунты, из которых собирается лента.
# Хотите свои — откройте доску на Pinterest, посмотрите адрес
# (например https://www.pinterest.com/vasya/priroda/) и впишите "vasya/priroda".
SOURCES = [
    # --- мемы: старые и сегодняшние -----------------------------------
    "alicelvis/russian-memes",
    "radvilestad17/русские-мемы",
    "levulia31/смешные-картинки",
    "vvkusk/мем",
    "korzlera722/самые-смешные-картинки",
    "bioniclekid/dank-memes",
    "FancyPeacock123/dank-memes",
    "dankyourself/funny-memes",
    # "anya/Мемы",                 # 404: доски нет или она приватная
    "notmore469/for-PinLite",  
    "notmore469/ПОСХАЛКА", # в адресе дефис, не пробел
    "notmore469/Смешное",
    "Gulya/Мемы",
    # --- Y2K ---------------------------------------------------------
    "aesthetics/y2k-aesthetic",
    "codywalton/design-y2k-aesthetic",
    "notmore469/2k17",
    "notmore469/Пейзажи",
    # --- старая техника -----------------------------------------------
    "ilroberto/retro-tech",
    "cuauhtemouc/retro-tech",
    "andiroo42/retro-tech",
    "notmore469/рисунки",

    # --- older brother core -------------------------------------------
    "23rdboy/older-brother-core",
    "ch0c0_m1lk_/2000s-older-brother-core",
    "theresacrabonyoursleeve/2000s-older-brother-core",
    "notmore469/WMP",

    # --- 2007 / 2010-е / 2017 -----------------------------------------
    "heinlinxtun/2007-aesthetic",
    "themalesoprano/2010s-core",
    "princeofweebhell/2017-aesthetic",

    # --- retro --------------------------------------------------------
    "corbinpresnar/1980s-to-2000s-retro-aesthetic",

    # --- природа (для разбавки) ---------------------------------------
    "loverosebee/mountains-landscapes",
    "nonni2418/photos-sea-forest-mountains-trees",
]

MAX_PINS = 1200

# Брать ли видео-пины (показывается их картинка-постер).
INCLUDE_VIDEO = True          # сколько всего пинов хранить в ленте
CARD_WIDTH_DP = 109     # ширина картинки в карточке (совпадает с клиентом)
CARD_MIN, CARD_MAX = 60, 320

WIDGET_BOARD = "https://widgets.pinterest.com/v3/pidgets/boards/%s/pins/"
WIDGET_USER = "https://widgets.pinterest.com/v3/pidgets/users/%s/pins/"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

TAG_RE = re.compile(r"<[^>]+>")


# ------------------------------------------------------------------ утилиты

def clean_text(text):
    """Убирает html-теги и лишние пробелы, обрезает до 80 символов."""
    if not text:
        return ""
    text = html.unescape(str(text))
    text = TAG_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:80]


def card_height(width, height):
    """Высота карточки в dp — тот же расчёт, что в приложении."""
    try:
        width, height = float(width), float(height)
    except (TypeError, ValueError):
        return 150
    if width <= 0 or height <= 0:
        return 150
    dp = int(round(CARD_WIDTH_DP * height / width))
    return max(CARD_MIN, min(CARD_MAX, dp))


def pick_images(pin):
    """Возвращает (thumb_url, full_url) из структуры виджета."""
    images = pin.get("images") or {}
    thumb = full = None
    for key in ("236x", "237x"):
        if images.get(key, {}).get("url"):
            thumb = images[key]["url"]
            break
    for key in ("564x", "originals", "236x"):
        if images.get(key, {}).get("url"):
            full = images[key]["url"]
            break
    if not thumb:
        for candidate in images.values():
            if isinstance(candidate, dict) and candidate.get("url"):
                thumb = candidate["url"]
                break
    return thumb, full or thumb


def image_size(pin, url):
    """Достаёт размеры картинки из того же ответа Pinterest."""
    for key, candidate in (pin.get("images") or {}).items():
        if isinstance(candidate, dict) and candidate.get("url") == url:
            return candidate.get("width"), candidate.get("height")
    return None, None


def force_scheme(url, use_https):
    """Android 2.3 не умеет современный TLS — по умолчанию ставим http."""
    if not url:
        return url
    if use_https:
        return url.replace("http://", "https://", 1)
    return url.replace("https://", "http://", 1)


def http_get(url, timeout=25):
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def widget_url(source):
    source = source.strip()
    if not source:
        return None
    def esc(value):
        # русские названия досок надо превращать в %D0%93... иначе сервер
        # Pinterest не поймёт адрес
        return urllib.parse.quote(value, safe="")

    if source.startswith("@"):
        return WIDGET_USER % esc(source[1:])
    if "pinterest.com/" in source:            # вставили ссылку на доску
        tail = source.split("pinterest.com/", 1)[1].strip("/")
        parts = [p for p in tail.split("/") if p]
        if len(parts) >= 2:
            return WIDGET_BOARD % (esc(parts[0]) + "/" + esc(parts[1]))
        if len(parts) == 1:
            return WIDGET_USER % esc(parts[0])
        return None
    if source.startswith("board:"):
        source = source[6:]
    if "/" in source:
        user, _, board = source.partition("/")
        return WIDGET_BOARD % (esc(user) + "/" + esc(board))
    return WIDGET_USER % esc(source)


def fetch_source(source, use_https, log=print):
    """Возвращает список пинов одной доски/аккаунта."""
    url = widget_url(source)
    if not url:
        return []

    try:
        raw = http_get(url)
    except urllib.error.HTTPError as error:
        log("  %-28s HTTP %s (пропускаю)" % (source, error.code))
        return []
    except Exception as error:
        log("  %-28s ошибка сети: %s (пропускаю)" % (source, error))
        return []

    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError:
        log("  %-28s ответ не JSON (пропускаю)" % source)
        return []

    pins = (payload.get("data") or {}).get("pins") or []
    result = []

    for pin in pins:
        pin_id = str(pin.get("id") or "").strip()
        if not pin_id.isdigit():
            continue
        # Видео-пины тоже берём: у них есть постер-картинка (обычный JPEG),
        # а сам ролик на старом Android всё равно не проиграть — покажется
        # картинка. Отключить: INCLUDE_VIDEO = False.
        if INCLUDE_VIDEO is False and (pin.get("is_video") or pin.get("story_pin_data")):
            continue
        thumb, full = pick_images(pin)
        if not thumb or not full:
            continue

        width, height = image_size(pin, full) or image_size(pin, thumb)
        title = clean_text(pin.get("description")) or "Pinterest"

        result.append({
            "id": pin_id,
            "title": title,
            "height": card_height(width, height),
            "thumb": force_scheme(thumb, use_https),
            "full": force_scheme(full, use_https),
            "source": "pinterest",
            "link": html.unescape(pin.get("link") or
                                  "https://www.pinterest.com/pin/%s/" % pin_id),
        })

    log("  %-28s пинов: %d" % (source, len(result)))
    return result


# -------------------------------------------------------------------- сборка

def build(sources, use_https=False, max_pins=MAX_PINS, log=print):
    log("Собираю ленту Pinterest (без токена, через публичные виджеты):")
    seen = {}
    for source in sources:
        for item in fetch_source(source, use_https, log=log):
            seen.setdefault(item["id"], item)

    items = list(seen.values())
    random.shuffle(items)
    items = items[:max_pins]

    feed = {
        "generator": "PinLite feed builder 1.0",
        "updated": int(time.time()),
        "updated_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(items),
        "sources": sources,
        "items": items,
    }
    return feed


def write_feed(feed, path):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(feed, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ------------------------------------------------------------------ проверка

def selftest(path):
    """Проверяем, что файл годный: поля на месте, картинки реально открываются."""
    with open(path, encoding="utf-8") as handle:
        feed = json.load(handle)

    items = feed.get("items") or []
    print("Проверка %s" % path)
    print("  записей: %d" % len(items))
    if not items:
        print("  ОШИБКА: лента пустая")
        return 1

    problems = 0
    checked_image = False
    for item in items:
        for field in ("id", "title", "height", "thumb", "full"):
            if field not in item:
                print("  ОШИБКА: у записи %s нет поля %s" % (item.get("id"), field))
                problems += 1
        if not re.match(r"^[A-Za-z0-9_-]{1,64}$", str(item.get("id", ""))):
            print("  ОШИБКА: id %r не подходит приложению" % item.get("id"))
            problems += 1
        if "pinimg.com" not in str(item.get("thumb")):
            print("  ОШИБКА: миниатюра не с pinimg: %s" % item.get("thumb"))
            problems += 1

        if not checked_image:
            url = item.get("thumb", "")
            try:
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(request, timeout=20) as response:
                    data = response.read()
                is_jpeg = data[:2] == b"\xff\xd8"
                print("  картинка %s -> HTTP %s, %d байт, JPEG: %s"
                      % (url[:60] + "...", response.status, len(data), is_jpeg))
                if not is_jpeg:
                    problems += 1
            except Exception as error:
                print("  ОШИБКА: картинка не открылась: %s" % error)
                problems += 1
            checked_image = True

    print("  ИТОГ: %s" % ("проблем нет" if not problems else "проблем: %d" % problems))
    return 0 if not problems else 1


# ---------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(description="Сборка ленты Pinterest для PinLite")
    parser.add_argument("--out", default="feed.json", help="куда писать ленту")
    parser.add_argument("--limit", type=int, default=MAX_PINS, help="максимум пинов")
    parser.add_argument("--https", action="store_true", help="оставить https-адреса")
    parser.add_argument("--selftest", action="store_true", help="только проверить готовый файл")
    parser.add_argument("--source", action="append", default=None,
                        help="добавить источник (можно несколько раз)")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest(args.out)

    sources = args.source if args.source else SOURCES
    feed = build(sources, use_https=args.https, max_pins=args.limit)

    if not feed["items"]:
        print("")
        print("Пинов не собрано. Скорее всего Pinterest временно не отдаёт данные")
        print("или изменил формат. Попробуйте позже или измените SOURCES.")
        return 1

    write_feed(feed, args.out)
    print("")
    print("Готово: %s — %d пинов, %.1f КБ"
          % (args.out, feed["count"], os.path.getsize(args.out) / 1024.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
