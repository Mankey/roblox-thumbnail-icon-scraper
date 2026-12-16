"""Download thumbnails of the top Roblox games, sorted into one folder per genre.

Uses Roblox's public web APIs (no login needed):
  - explore-api get-sorts          -> every ranking list on the discover page (~27 lists, ~800 games)
  - games v1/games                 -> each game's genre and subgenre (e.g. Simulation / Tycoon)
  - thumbnails multiget/thumbnails -> each game's thumbnail images (max 768x432)

Files are named after the game ("Grow a Garden.png", "Grow a Garden (2).png", ...) and saved in
a folder for the game's genre, e.g. thumbnails\\Simulation\\Grow a Garden.png.

Examples:
  python scrape_top_games.py                              # top 50 games, 1 thumbnail each
  python scrape_top_games.py --all --per-game 3           # every listed game (~800), up to 3 each
  python scrape_top_games.py --all --genre Simulation     # only Simulation games
  python scrape_top_games.py --all --genre Simulation --subgenre Tycoon
  python scrape_top_games.py --list-genres                # show the genre / subgenre names
  python scrape_top_games.py --list-sorts                 # show the available ranking lists

Nothing is downloaded twice: every image id is recorded in _scraped_manifest.csv in the output
folder, and older files named like rbx_<game>_<imageId>.png are recognised too. Keep the
manifest; it is what remembers which images you already have.
Only uses the Python standard library, so any Python 3.9+ works.
"""
import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE
DEFAULT_OUT = HERE / "thumbnails"
# These lists come first; every other list Roblox currently offers follows after them.
PRIORITY_SORTS = ["top-playing-now", "top-trending", "top-earning", "most-popular", "top-rated", "up-and-coming"]
IMAGE_ID = re.compile(r"_(\d{6,})\.(png|jpe?g|webp)$", re.I)  # old names: rbx_<game>_<imageId>.png
UA = {"User-Agent": "Mozilla/5.0 (DemsThumbnailStudio scraper)", "Accept": "application/json"}
MANIFEST_HEADER = ["file", "rank", "game", "universeId", "placeId", "players", "genre", "sort", "imageId", "scraped"]

# Roblox's genre list (genre -> subgenres), as returned by games.roblox.com.
GENRES = {
    "Action": ["Battlegrounds & Fighting", "Music & Rhythm", "Open World Action"],
    "Adventure": ["Exploration", "Scavenger Hunt", "Story"],
    "Education": [],
    "Entertainment": ["Music & Audio", "Showcase & Hub", "Video"],
    "Obby & Platformer": ["Classic Obby", "Runner", "Tower Obby"],
    "Party & Casual": ["Childhood Game", "Coloring & Drawing", "Minigame", "Quiz"],
    "Puzzle": ["Escape Room", "Match & Merge", "Word"],
    "Roleplay & Avatar Sim": ["Animal Sim", "Dress Up", "Life", "Morph Roleplay", "Pet Care"],
    "RPG": ["Action RPG", "Open World & Survival RPG", "Turn-based RPG"],
    "Shooter": ["Battle Royale", "Deathmatch Shooter", "PvE Shooter"],
    "Shopping": ["Avatar Shopping"],
    "Simulation": ["Idle", "Incremental Simulator", "Physics Sim", "Sandbox", "Tycoon", "Vehicle Sim"],
    "Social": [],
    "Sports & Racing": ["Racing", "Sports"],
    "Strategy": ["Board & Card Games", "Tower Defense"],
    "Survival": ["1 vs All", "Escape"],
}


def get_json(url, tries=5):
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:  # rate limited / server hiccup: back off and retry
                time.sleep(2 ** attempt)
                continue
            raise
        except urllib.error.URLError:
            time.sleep(2 ** attempt)
    raise RuntimeError(f"Gave up on {url}")


def all_sorts():
    """Every ranking list on Roblox's discover page (follows the page tokens), in page order."""
    sid, token, sorts = str(uuid.uuid4()), None, []
    for _ in range(20):
        q = {"sessionId": sid, "device": "computer", "country": "all"}
        if token:
            q["sortsPageToken"] = token
        data = get_json(f"https://apis.roblox.com/explore-api/v1/get-sorts?{urllib.parse.urlencode(q)}")
        sorts += [s for s in data.get("sorts", []) if s.get("games")]
        token = data.get("nextSortsPageToken")
        if not token:
            break
    return sorts


def genre_sort_id(genre):
    """'Roleplay & Avatar Sim' -> 'trending-in-roleplay-and-avatar-sim' (Roblox's per-genre chart)."""
    return "trending-in-" + re.sub(r"[^a-z0-9]+", "-", genre.lower().replace("&", "and")).strip("-")


def ranked_games(wanted, count, lead=None):
    """Games across the chosen lists in ranked order, de-duplicated, sponsored slots skipped.
    `lead` = list ids to put first (e.g. a genre's trending chart)."""
    sorts = all_sorts()
    by_id = {s["sortId"]: s for s in sorts}
    if wanted:
        for w in wanted:
            if w not in by_id:
                print(f"  (list '{w}' isn't available right now; see --list-sorts)")
        order = [w for w in wanted if w in by_id]
    else:
        first = [x for x in (lead or []) + PRIORITY_SORTS if x in by_id]
        order = list(dict.fromkeys(first)) + [s["sortId"] for s in sorts if s["sortId"] not in first]
    games, seen = [], set()
    for sort_id in order:
        for g in by_id[sort_id]["games"]:
            if g.get("isSponsored") or g["universeId"] in seen:
                continue
            seen.add(g["universeId"])
            games.append({**g, "sort": sort_id})
            if count and len(games) >= count:
                return games
    return games


def add_genres(games, stop=None):
    """Fill in g['genre'] and g['subgenre'] for every game (50 per request)."""
    ids = [g["universeId"] for g in games]
    info = {}
    for i in range(0, len(ids), 50):
        if stop is not None and stop.is_set():
            break
        batch = ids[i:i + 50]
        try:
            data = get_json(f"https://games.roblox.com/v1/games?universeIds={','.join(map(str, batch))}")["data"]
        except Exception:
            continue
        for d in data:
            info[d["id"]] = (d.get("genre_l1") or "", d.get("genre_l2") or "")
        time.sleep(0.2)
    for g in games:
        l1, l2 = info.get(g["universeId"], (g.get("genreL1") or "", ""))
        g["genre"], g["subgenre"] = l1, l2
    return games


def genre_matches(g, genre, subgenre):
    """genre must match exactly (blank = any); subgenre is a case-insensitive 'contains' match."""
    if genre and g.get("genre", "").lower() != genre.lower():
        return False
    if subgenre and subgenre.lower() not in g.get("subgenre", "").lower():
        return False
    return True


def already_have(out: Path, manifest: Path):
    """Image ids already downloaded: from the manifest, plus old-style file names under the folder."""
    ids = set()
    for p in out.rglob("*"):
        m = IMAGE_ID.search(p.name) if p.is_file() else None
        if m:
            ids.add(m.group(1))
    if manifest.exists():
        with open(manifest, encoding="utf-8") as f:
            ids |= {row["imageId"] for row in csv.DictReader(f) if row.get("imageId")}
    return ids


def thumbnails(universe_ids, per_game):
    """{universeId: [(imageId, imageUrl), ...]}; retries while Roblox is still rendering ('Pending')."""
    out = {}
    for i in range(0, len(universe_ids), 25):
        batch = universe_ids[i:i + 25]
        for attempt in range(4):
            q = urllib.parse.urlencode({"universeIds": ",".join(map(str, batch)), "countPerUniverse": per_game,
                                        "defaults": "true", "size": "768x432", "format": "Png", "isCircular": "false"})
            data = get_json(f"https://thumbnails.roblox.com/v1/games/multiget/thumbnails?{q}")["data"]
            pending = False
            for entry in data:
                thumbs = entry.get("thumbnails") or []
                pending |= any(t["state"] == "Pending" for t in thumbs)
                out[entry["universeId"]] = [(str(t["targetId"]), t["imageUrl"]) for t in thumbs
                                            if t["state"] == "Completed" and t.get("imageUrl")]
            if not pending:
                break
            time.sleep(2)
        time.sleep(0.5)  # be polite
    return out


def slug(name):
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")[:40] or "game"


def clean_name(name, fallback="Game"):
    """A Windows-safe file/folder name that still reads like the original ('Grow a Garden')."""
    n = name.encode("ascii", "ignore").decode()            # drop emoji and other symbols
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", n)
    n = re.sub(r"\[\s*\]|\(\s*\)|\{\s*\}", " ", n)         # brackets that only held emoji
    n = re.sub(r"\s+", " ", n).strip(" .-_")[:80].strip(" .")
    if n.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(COM|LPT)\d", n.upper()):
        n += "_"
    return n or fallback


def genre_folder(out: Path, g):
    """out/<Genre>  (games with no genre go to out/Other)."""
    return out / clean_name(g.get("genre") or "", "Other")


def save_path(folder: Path, game_name):
    """folder/<Game>.png, or <Game> (2).png, (3)... if that name is taken."""
    base = clean_name(game_name)
    p, n = folder / f"{base}.png", 2
    while p.exists():
        p, n = folder / f"{base} ({n}).png", n + 1
    return p


def genre_label(g):
    return " / ".join(x for x in (g.get("genre"), g.get("subgenre")) if x)


def main():
    # Game names often contain emoji, which the Windows console can't print by default.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=50, help="number of games to look at (default 50)")
    ap.add_argument("--all", action="store_true", help="look at every game in every list (~800)")
    ap.add_argument("--per-game", type=int, default=1, choices=range(1, 11), metavar="1-10",
                    help="thumbnails per game; 1 = the main one (default 1)")
    ap.add_argument("--max-new", type=int, default=0, help="stop after this many NEW images (default: no limit)")
    ap.add_argument("--sort", help="only these lists, comma-separated (see --list-sorts). Default: all lists, top ones first")
    ap.add_argument("--genre", help='only this genre, e.g. "Simulation" (see --list-genres)')
    ap.add_argument("--subgenre", help='only this subgenre, e.g. "Tycoon" (partial match is fine)')
    ap.add_argument("--list-sorts", action="store_true", help="print the available ranking lists and exit")
    ap.add_argument("--list-genres", action="store_true", help="print the genre and subgenre names and exit")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"output folder (default: {DEFAULT_OUT})")
    args = ap.parse_args()

    if args.list_sorts:
        for s in all_sorts():
            print(f"  {s['sortId']:<40} {len(s['games']):>3} games  ({s.get('sortDisplayName', '')})")
        return
    if args.list_genres:
        for g, subs in GENRES.items():
            print(f"  {g:<24} {', '.join(subs)}")
        return
    if args.genre:
        match = [g for g in GENRES if g.lower() == args.genre.strip().lower()]
        if not match:
            sys.exit(f"Unknown genre '{args.genre}'. Use one of: {', '.join(GENRES)}")
        args.genre = match[0]

    args.out.mkdir(parents=True, exist_ok=True)
    manifest = args.out / "_scraped_manifest.csv"
    have = already_have(args.out, manifest)
    print(f"Already have {len(have)} scraped images - those will be skipped.")
    wanted = [w.strip() for w in args.sort.split(",")] if args.sort else None
    filtering = bool(args.genre or args.subgenre)
    print("Fetching ranked games...")
    lead = [genre_sort_id(args.genre)] if args.genre else None
    games = ranked_games(wanted, 0 if (args.all or filtering) else args.count, lead)
    if not games:
        sys.exit("No games returned. Roblox's API may have changed or be down.")
    print(f"Got {len(games)} games. Looking up genres...")
    add_genres(games)
    if filtering:
        games = [g for g in games if genre_matches(g, args.genre, args.subgenre)]
        if not args.all:
            games = games[:args.count]
        print(f"{len(games)} games match {args.genre or 'any genre'}{' / ' + args.subgenre if args.subgenre else ''}.")
    print("Fetching thumbnail lists...")
    thumbs = thumbnails([g["universeId"] for g in games], args.per_game)

    saved = skipped = missing = 0
    new_file = not manifest.exists()
    with open(manifest, "a", newline="", encoding="utf-8") as mf:
        w = csv.writer(mf)
        if new_file:
            w.writerow(MANIFEST_HEADER)
        for rank, g in enumerate(games, 1):
            if args.max_new and saved >= args.max_new:
                print(f"\nReached --max-new {args.max_new}.")
                break
            images = thumbs.get(g["universeId"], [])
            if not images:
                missing += 1
                continue
            for image_id, url in images:
                if image_id in have:
                    skipped += 1
                    continue
                if args.max_new and saved >= args.max_new:
                    break
                folder = genre_folder(args.out, g)
                folder.mkdir(parents=True, exist_ok=True)
                path = save_path(folder, g["name"])
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]})
                    with urllib.request.urlopen(req, timeout=60) as r:
                        path.write_bytes(r.read())
                except Exception as e:  # one broken image shouldn't stop the run
                    print(f"  #{rank:>3} {g['name'][:40]:<40} download failed: {e}")
                    continue
                saved += 1
                have.add(image_id)
                w.writerow([path.relative_to(args.out).as_posix(), rank, g["name"], g["universeId"], g.get("rootPlaceId"),
                            g.get("playerCount"), genre_label(g), g["sort"], image_id, time.strftime("%Y-%m-%d %H:%M")])
                mf.flush()  # keep the manifest correct even if the run is interrupted
                print(f"  #{rank:>3} {g['name'][:40]:<40} {g.get('playerCount') or 0:>9,} playing  -> "
                      f"{path.relative_to(args.out)}")
                time.sleep(0.2)

    print(f"\nDone: {saved} new, {skipped} skipped (already had), {missing} games without thumbnails.")
    print(f"Folder: {args.out}")


if __name__ == "__main__":
    main()
