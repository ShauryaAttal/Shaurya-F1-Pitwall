#!/usr/bin/env python3
"""Refresh independent RSS and championship snapshots for the Pit Wall."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

import re
import xml.etree.ElementTree as ET
from html import unescape

ROOT = Path(__file__).resolve().parents[1]
CONTENT_FILE = ROOT / "data" / "content.json"
API_BASE = "https://api.jolpi.ca/ergast/f1"

RSS_FEEDS = [
    ("BBC F1", "https://feeds.bbci.co.uk/sport/formula1/rss.xml?edition=int"),
    ("Autosport", "https://www.autosport.com/rss/f1/news/"),
    ("Motorsport.com", "https://www.motorsport.com/rss/f1/news/"),
]

def fetch_json(url: str) -> dict:
    request = Request(
        url,
        headers={
            "User-Agent": "pitwall-updater/1.0 (+https://github.com)",
            "Accept": "application/json",
        },
    )
    with urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def standings(base, kind, season, race_round, minimum):
    data = fetch_json(f"{base}/{kind.lower()}Standings.json")
    table = data["MRData"]["StandingsTable"]["StandingsLists"][0]
    rows = table[f"{kind}Standings"]
    if (int(table["season"]) != season or int(table["round"]) != race_round
            or len(rows) < minimum):
        raise ValueError(f"Incomplete or mismatched {kind} standings")
    for position, row in enumerate(rows, 1):
        if int(row["position"]) != position or not row[kind].get(
                "familyName" if kind == "Driver" else "name"):
            raise ValueError(f"Invalid {kind} row")
        if kind == "Driver" and not row["Constructors"][0]["name"]:
            raise ValueError("Missing driver team")
        points = float(row["points"])
        if not 0 <= points < float("inf"):
            raise ValueError("Invalid points")
        row["points"] = int(points) if points.is_integer() else points
    if not rows[0]["points"]:
        raise ValueError("Empty championship")
    return rows


def full_name(driver: dict) -> str:
    return f"{driver.get('givenName', '')} {driver.get('familyName', '')}".strip()

def clean_html(text: str) -> str:
    text = unescape(text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def fetch_rss_feed(source: str, url: str, limit: int = 3) -> list[dict]:
    request = Request(
        url,
        headers={
            "User-Agent": "pitwall-rss/1.0 (+https://github.com)",
            "Accept": "application/rss+xml, application/xml, text/xml",
        },
    )

    with urlopen(request, timeout=20) as response:
        xml_text = response.read().decode("utf-8", errors="ignore")

    root = ET.fromstring(xml_text)
    items = []

    for item in root.findall(".//item")[:limit]:
        title = clean_html(item.findtext("title", ""))
        link = clean_html(item.findtext("link", ""))
        description = clean_html(item.findtext("description", ""))

        if not title:
            continue

        items.append(
            {
                "number": "00",
                "variant": "neutral",
                "kicker": source,
                "headline": title,
                "body": description[:180] + ("..." if len(description) > 180 else ""),
                "url": link,
            }
        )

    return items


def build_rss_news(previous, limit: int = 8) -> list[dict]:
    news = []
    refreshed = False

    for source, url in RSS_FEEDS:
        try:
            items = fetch_rss_feed(source, url, limit=3)
        except Exception as e:
            print(f"RSS failed for {source}: {e}")

            items = []
        if items:
            refreshed = True
            news.extend(items)
        else:
            news.extend(dict(item) for item in previous if item.get("kicker") == source)

    if not refreshed:
        return []
    for idx, item in enumerate(news[:limit], start=1):
        item["number"] = str(idx).zfill(2)

    return news[:limit]

def build_updates(season, meta, previous):
    base = f"{API_BASE}/{season}"
    races = fetch_json(f"{base}/last/results.json")["MRData"]["RaceTable"]["Races"]
    if not races:
        raise ValueError("No completed race yet")
    last_race = races[0]
    race_round = int(last_race["round"])
    if (int(last_race["season"]) != season or race_round < 1
            or (season == meta["season"] and race_round < meta.get("round", 0))
            or not last_race["raceName"] or len(last_race["Results"]) < 3):
        raise ValueError("Incomplete or stale race")
    for i, row in enumerate(last_race["Results"][:3], 1):
        if (int(row["position"]) != i or not row["Driver"]["familyName"]
                or not row["Constructor"]["name"]):
            raise ValueError("Invalid podium")

    drivers = standings(base, "Driver", season, race_round, 10)
    constructors = standings(base, "Constructor", season, race_round, 10)
    if season == meta["season"] and len(constructors) < len(previous["constructors"]):
        raise ValueError("Partial constructor standings")

    # A failed schedule lookup cannot prove that the championship is over.
    final = False
    upcoming = None
    try:
        schedule = fetch_json(f"{base}.json")["MRData"]
        events = schedule["RaceTable"]["Races"]
        if (len(events) != int(schedule["total"]) or len(events) < race_round
                or any(int(event["season"]) != season or int(event["round"]) != i
                       for i, event in enumerate(events, 1))):
            raise ValueError("Incomplete schedule")
        final = race_round == len(events)
        if not final:
            event = events[race_round]
            if not event["raceName"] or not event["date"] or not event["Circuit"]["Location"]:
                raise ValueError("Missing next race details")
            upcoming = event
    except Exception as error:
        print(f"Schedule unavailable: {error}")

    leader = drivers[0]
    second = drivers[1]
    leader_points = leader["points"]
    second_points = second["points"]
    gap = max(0, leader_points - second_points)

    leader_name = full_name(leader.get("Driver", {}))
    second_name = full_name(second.get("Driver", {}))

    top_constructor = constructors[0]
    top_constructor_name = top_constructor.get("Constructor", {}).get("name", "Unknown")
    top_constructor_points = top_constructor.get("points", "0")

    winner_name = full_name(last_race["Results"][0]["Driver"])
    race_name = last_race["raceName"]
    circuit_name = last_race.get("Circuit", {}).get("circuitName", "")

    if upcoming:
        next_race_name = upcoming.get("raceName", "TBA")
        next_race_date = upcoming.get("date", "TBA")
        next_race_time = upcoming.get("time", "00:00:00Z")
        next_circuit = upcoming.get("Circuit", {}).get("circuitName", "TBA")
        next_country = upcoming.get("Circuit", {}).get("Location", {}).get("country", "TBA")
        next_round = upcoming.get("round", "TBA")
    else:
        next_race_name = "TBA"
        next_race_date = "TBA"
        next_race_time = "00:00:00Z"
        next_circuit = "TBA"
        next_country = "TBA"
        next_round = "TBA"

    updates = {
        "stats": [
            {
                "label": "Championship Lead",
                "valuePrefix": f"+{gap}",
                "valueEm": "",
                "valueSuffix": " pts",
                "sub": f"{leader_name} over {second_name}",
            },
            {
                "label": "Current Leader",
                "valuePrefix": leader_name,
                "valueEm": "",
                "valueSuffix": "",
                "sub": f"{leader_points} points after {race_name}",
            },
            {
                "label": "Constructors Lead",
                "valuePrefix": top_constructor_name,
                "valueEm": "",
                "valueSuffix": "",
                "sub": f"{top_constructor_points} points",
            },
            {
                "label": "Next Race",
                "valuePrefix": next_race_name,
                "valueEm": "",
                "valueSuffix": "",
                "sub": next_race_date,
            },
        ],
        "ticker": [
            {"sym": "LEADER", "val": leader_name.upper(), "pts": f"{leader_points} PTS"},
            {"sym": "P2", "val": second_name.upper(), "pts": f"{second_points} PTS"},
            {"sym": "CON", "val": top_constructor_name.upper(), "pts": f"{top_constructor_points} PTS"},
            {"sym": "LAST WIN", "val": winner_name.upper(), "pts": race_name.upper()},
            {"sym": "NEXT", "val": next_race_name.upper(), "pts": next_race_date},
        ],
        "nextRace": {
            "name": next_race_name,
            "date": next_race_date,
            "timeUtc": next_race_time,
            "circuit": next_circuit,
            "country": next_country,
            "round": str(next_round),
        },
        "drivers": [],
        "constructors": [],
    }

    for item in drivers[:10]:
        driver = item.get("Driver", {})
        constructor = (item.get("Constructors") or [{}])[0]
        updates["drivers"].append(
            {
                "position": item.get("position", ""),
                "name": full_name(driver),
                "code": driver.get("code") or driver.get("driverId", "")[:3].upper(),
                "constructor": constructor.get("name", ""),
                "nationality": driver.get("nationality", "").upper()[:3],
                "points": item["points"],
                "gapToLeader": max(0, leader_points - item["points"]),
            }
        )

    max_constructor_points = top_constructor_points
    for item in constructors:
        constructor = item.get("Constructor", {})
        points = item["points"]
        updates["constructors"].append(
            {
                "position": item.get("position", ""),
                "name": constructor.get("name", ""),
                "nationality": constructor.get("nationality", "").upper()[:3],
                "points": points,
                "barPercent": 0 if max_constructor_points == 0 else round((points / max_constructor_points) * 100),
            }
        )

    podium_rows = []
    for i, result in enumerate(last_race.get("Results", [])[:3], start=1):
        driver = result.get("Driver", {})
        constructor = (result.get("Constructor") or {}).get("name", "")
        podium_rows.append(
            {
                "position": f"P{i}",
                "name": full_name(driver),
                "team": constructor,
                "time": result.get("Time", {}).get("time")
                or result.get("status", "TBA"),
            }
        )
    updates["podium"] = {
        "headline": f"{race_name} · {circuit_name or 'Result'}",
        "rows": podium_rows,
    }
    if not upcoming and not final and season == meta["season"]:
        old = previous["nextRace"]
        if old["round"].isdigit() and int(old["round"]) > race_round:
            updates["nextRace"] = old
            updates["stats"][3] = previous["stats"][3]
            updates["ticker"][4] = previous["ticker"][4]
    updates["meta"] = {**meta, "season": season, "round": race_round, "final": final}
    return updates


def finalize(content):
    season = content["meta"]["season"]
    content["meta"]["final"] = True
    for stat, label in zip(content["stats"], ("Final Margin", "Drivers Champion", "Constructors Champion")):
        stat["label"] = f"{season} {label}"
    content["ticker"][0]["sym"] = f"{season} CHAMPION"
    content["ticker"][2]["sym"] = f"{season} CON"
    content["ticker"][3]["sym"] = f"{season} LAST WIN"
    headline = content["podium"]["headline"]
    if not headline.startswith(f"{season} · "):
        content["podium"]["headline"] = f"{season} · {headline}"


def refresh(content, year):
    meta = content["meta"]
    if year > meta["season"] and not meta["final"]:
        finalize(content)
    if year > meta["season"] or (year == meta["season"] and not meta["final"]):
        try:
            updates = build_updates(year, meta, content)
            if updates["meta"]["final"]:
                finalize(updates)
            content.update(updates)
        except Exception as error:
            print(f"Keeping saved championship: {error}")

    news = build_rss_news(content.get("news", []))
    if news:
        content["news"] = news


def main():
    original = CONTENT_FILE.read_text(encoding="utf-8-sig")
    content = json.loads(original)
    now = datetime.now(timezone.utc)
    refresh(content, now.year)
    if content == json.loads(original):
        print("No content changes")
        return
    content["meta"]["lastUpdatedUtc"] = now.isoformat(timespec="seconds").replace("+00:00", "Z")
    CONTENT_FILE.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
