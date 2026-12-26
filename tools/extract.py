#!/usr/bin/env python3
"""Liest alle Objekt-Positionen der aktuellen Battle-Royale-Insel über die freie FN Api (https://fn-api.cc).

Schritt 1: python3 tools/extract.py <arbeitsordner> [Kartenname]
Schritt 2: python3 tools/build_data.py <arbeitsordner>

Bleibt absichtlich unter dem Limit der API (240 Anfragen/Minute).
"""
import json, os, sys, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

API = "https://prod.fn-api.cc/v1"
WORK = sys.argv[1]
MAP = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("-") else "Vega_Terrain"
RATE = 3.4  # Anfragen pro Sekunde
os.makedirs(WORK, exist_ok=True)
lock = threading.Lock()
next_slot = [time.time()]


def get(url, raw=False):
    for attempt in range(6):
        with lock:
            t = max(time.time(), next_slot[0])
            next_slot[0] = t + 1 / RATE
        time.sleep(max(0, t - time.time()))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "fortnite-map-extract"})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
            return body.decode() if raw else json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            wait = int(e.headers.get("Retry-After") or 2 ** attempt)
            with lock:
                next_slot[0] = max(next_slot[0], time.time() + wait)
        except Exception:
            time.sleep(2 ** attempt)
    return None


def ref(o):
    """Index des Exports, auf den eine Objekt-Referenz zeigt."""
    try:
        return int(o["ObjectPath"].rsplit(".", 1)[1])
    except Exception:
        return None


def world_pos(exports, comp):
    """Position einer Komponente; Eltern-Komponenten werden mit Drehung (Yaw) eingerechnet."""
    import math
    x = y = z = 0.0
    seen = 0
    while comp is not None and seen < 12:
        seen += 1
        p = exports[comp].get("Properties") or {}
        loc = p.get("RelativeLocation") or {}
        yaw = math.radians((p.get("RelativeRotation") or {}).get("Yaw", 0) if seen > 1 else 0)
        s = p.get("RelativeScale3D") or {"X": 1, "Y": 1, "Z": 1}
        if seen > 1:
            x, y, z = x * s["X"], y * s["Y"], z * s["Z"]
            x, y = x * math.cos(yaw) - y * math.sin(yaw), x * math.sin(yaw) + y * math.cos(yaw)
        x += loc.get("X", 0); y += loc.get("Y", 0); z += loc.get("Z", 0)
        comp = ref(p["AttachParent"]) if p.get("AttachParent") else None
    return [round(x), round(y), round(z)]


def cell(path):
    data = get(f"{API}/assets/json?path={urllib.parse.quote(path[:-5], safe='')}")
    if data is None:
        return path, None
    ex = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list)), [])
    out = []
    for e in ex:
        p = e.get("Properties") or {}
        if "BlueprintGeneratedClass" not in str(e.get("Class")) or not p.get("RootComponent"):
            continue
        root = ref(p["RootComponent"])
        if root is None or root >= len(ex):
            continue
        loc = (ex[root].get("Properties") or {}).get("RelativeLocation")
        extra = {k: p[k] for k in ("SpawnChance", "ChanceToSpawn", "SearchLootTierGroup", "OverrideLootTierGroup",
                                   "SpawnLootTierGroup", "bAlwaysSpawn", "LootSpawnChance") if k in p}
        out.append([e["Type"], *(world_pos(ex, root) if loc else [None] * 3), extra])
    return path, out


def floor_loot(main_path):
    """Floor Loot liegt nicht als Position in den Dateien, aber jeder Punkt ist einer Kartenzelle (128 m) zugeordnet."""
    d = get(f"{API}/assets/json?path={urllib.parse.quote(main_path[:-5], safe='')}")
    bounds, remap = {}, []
    for e in d or []:
        if e["Type"] == "WorldPartitionRuntimeCellDataHashSet":
            bounds[e["Outer"]["ObjectName"].rstrip("'").split(".")[-1]] = e["Properties"].get("CellBounds")
        elif e["Type"] == "WorldPartitionLevelStreamingPolicy":
            remap = e["Properties"].get("SubObjectsToCellRemapping", [])
    count = {}
    for r in remap:
        b = bounds.get(r["Value"])
        if "FloorLoot" in r["Key"] and "Warmup" not in r["Key"] and b:
            size = round(b["Max"]["X"] - b["Min"]["X"])
            k = (round(b["Min"]["X"]), round(b["Min"]["Y"]), size)
            count[k] = count.get(k, 0) + 1
    with open(os.path.join(WORK, "floor.json"), "w") as f:
        json.dump([[*k, n] for k, n in count.items()], f)
    print(sum(count.values()), "Floor-Loot-Punkte", flush=True)


HIDDEN = ("Spawner_VendingMachine", "SpriteChest_Spawner")


def hidden_objects():
    """Automaten und Sprite-Truhen stehen nicht in den Zellen selbst. Ihr Platz ergibt sich aus dem
    Umriss (ContentBounds) der Zelle, in der fast immer genau ein solches Objekt liegt."""
    out = []
    for plugin in ("VendingMachine", "SpriteChest_Variants"):
        listing = get(f"{API}/assets/paths?extension=uasset&limit=0&format=text&path=" + plugin, raw=True) or ""
        hits = {l.strip() for l in listing.splitlines()
                if f"/{plugin}/" in l and f"/{MAP}/_Generated_/StreamingObject_" in l}
        for path in sorted(hits):
            box, names = {}, {}
            for e in get(f"{API}/assets/json?path={urllib.parse.quote(path[:-7], safe='')}") or []:
                p = e.get("Properties") or {}
                if e["Type"] == "WorldPartitionRuntimeCellDataHashSet":
                    box[e["Outer"]["ObjectName"].rstrip("'").split(":")[-1].split(".")[-1]] = p.get("ContentBounds")
                for r in p.get("SubObjectsToCellRemapping") or []:
                    if any(h in r["Key"] for h in HIDDEN):
                        names.setdefault(r["Value"], []).append(r["Key"].split("_UAID_")[0])
            for cell_name, keys in names.items():
                b = box.get(cell_name)
                if b:
                    mid = [round((b["Min"][a] + b["Max"][a]) / 2) for a in "XYZ"]
                    out += [[k, *mid, {"ungefaehr": True} if len(keys) > 1 else {}] for k in keys]
    with open(os.path.join(WORK, "hidden.json"), "w") as f:
        json.dump(out, f)
    print(len(out), "Automaten/Sprite-Truhen", flush=True)


def main():
    listing = get(f"{API}/assets/paths?extension=umap&limit=0&format=text", raw=True)
    cells = sorted({l.strip() for l in listing.splitlines() if f"/{MAP}/_Generated_/" in l})
    print(len(cells), "Zellen", flush=True)
    floor_loot(next(l.strip() for l in listing.splitlines() if l.strip().endswith(f"/Content/Maps/{MAP}.umap") and "/EDL/" not in l))
    hidden_objects()
    if "--nur-floor" in sys.argv:
        return
    done = 0
    with open(os.path.join(WORK, "actors.jsonl"), "w") as f, ThreadPoolExecutor(8) as pool:
        for path, actors in pool.map(cell, cells):
            f.write(json.dumps({"cell": path, "actors": actors}) + "\n")
            done += 1
            if done % 100 == 0:
                print(done, flush=True); f.flush()


main()
