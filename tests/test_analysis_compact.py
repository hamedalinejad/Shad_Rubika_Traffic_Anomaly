import json
from src import analysis_log as log

def test_rotation(tmp_path, monkeypatch):
    monkeypatch.setattr(log, '_MAX_LOG_BYTES', 2048)
    monkeypatch.setattr(log, '_LOG_BACKUPS', 2)
    for i in range(30):
        assert log.write_event(tmp_path, 'test', 'test', {'i': i, 'text': 'x'*300})
    files = list((tmp_path/'data/logs').glob('*.jsonl*'))
    assert len(files) == 3
    assert all(p.stat().st_size <= 2048 for p in files)
    assert json.loads((tmp_path/'data/logs/model_analysis.jsonl').read_text().splitlines()[-1])['details']['i'] == 29
    for p in files:
        for line in p.read_text().splitlines(): json.loads(line)

def test_seed_window(tmp_path, monkeypatch):
    monitor = log.AnalysisMonitor(tmp_path)
    monkeypatch.setattr(monitor, '_graphs', lambda: {s: {} for s in log._SERIES_IDS})
    calls = []
    monkeypatch.setattr(monitor, '_write_seed_series', lambda sid, graph, reason, lo, hi: calls.append(hi-lo))
    monitor._write_seed('test')
    assert calls == [log._DAY_MS-1]*2
