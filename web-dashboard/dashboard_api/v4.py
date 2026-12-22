import threading
import traceback
from urllib.parse import parse_qs
from collector_v4.collector import load_registry
from collector_v4.grid import GRID_MS, DAY_MS, due_slot, mature_slot, floor_slot
from src.builder_v4 import Pipeline, VERSION, now_ms, settings, window

def rebuild(pipelines, stop):
    while not stop.is_set():
        now = now_ms()
        for pipe in pipelines:
            if stop.is_set():
                return
            try:
                pipe.refresh(now=now)
            except Exception:
                if pipe.state != "error":
                    traceback.print_exc()
                pipe.state = "error"
        stop.wait(5)



def response(path, query, pipelines):
    now = now_ms()
    due = due_slot(now)
    params = parse_qs(query, max_num_fields=8)
    end = int(params.get("end", ["0"])[0])
    live = end == 0
    end = floor_slot(now) if live else min(due, floor_slot(end))
    slots = int(params.get("slots", ["360"])[0])
    if not 15 <= slots <= 7 * DAY_MS // GRID_MS:
        raise ValueError("Range")
    start = end - (slots - 1) * GRID_MS
    if end < 0:
        raise ValueError("Time")
    cfg = settings()
    response = dict(now=now, due=due, mature=mature_slot(now), start=start, end=end,
                    live=live, version=VERSION, graphs=[], cfg=cfg)
    for pipe in pipelines:
        graph = pipe.summary()
        if path == "/api/v4/monitor":
            result = window(pipe.current, start, end, live, mature_slot(now))
            if result:
                graph.update(result)
        response["graphs"].append(graph)
    return response
