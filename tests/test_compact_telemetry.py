import json
from core.model_analysis_telemetry import ModelAnalysisTelemetry

def test_compact_default(tmp_path):
    t = ModelAnalysisTelemetry(tmp_path)
    t._write_record({'record_type':'raw_source_history_chunk','rows':[[1,2]]})
    t._write_record({'record_type':'model_point','point':{'expected':100,'lower_95':90,'upper_95':110,'observed_value':120},'point_full':{'huge':'x'*10000}})
    t._write_record({'record_type':'source_point_delta','rows':[{'revision_kind':'new'},{'revision_kind':'corrected','timestamp_ms':1}]})
    rows = [json.loads(x) for x in t.log_path.read_text().splitlines()]
    assert not any(r['record_type']=='raw_source_history_chunk' for r in rows)
    assert rows[-2]['point']['observed_value']==120 and 'point_full' not in rows[-2]
    assert rows[-1]['new_row_count']==1 and len(rows[-1]['rows'])==1
    t.close()

def test_rotation(tmp_path, monkeypatch):
    import core.model_analysis_telemetry as m
    t=ModelAnalysisTelemetry(tmp_path)
    monkeypatch.setattr(m,'MAX_LOG_BYTES',4096)
    for i in range(30):
        assert t._write_record({'record_type':'event','message':'x'*1000})
    files=list(t.log_dir.glob('model_analysis.jsonl*'))
    assert len(files)<=4 and all(p.stat().st_size<=4096 for p in files)
    t.close()
