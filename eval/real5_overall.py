"""Overall of an OmniDocBench v1_5 end2end result file (page-level averages, as in the v1.5 result tables)."""
import json
import sys

r = json.load(open(sys.argv[1]))
text = r["text_block"]["all"]["Edit_dist"]["ALL_page_avg"]
cdm = r["display_formula"]["page"]["CDM"]["ALL"] * 100
teds = r["table"]["page"]["TEDS"]["ALL"] * 100
teds_s = r["table"]["page"].get("TEDS_structure_only", {}).get("ALL")
ro = r["reading_order"]["all"]["Edit_dist"].get("ALL_page_avg")
print(json.dumps(dict(overall=((1 - text) * 100 + cdm + teds) / 3, text_edit=text, formula_cdm=cdm, table_teds=teds,
                      table_teds_s=None if teds_s is None else teds_s * 100, reading_order=ro), indent=1))
