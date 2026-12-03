"""Check the displayed Phase B tables against reviewed observations at their printed precision."""
import argparse
from pathlib import Path
import re
import json
from scripts.phase_b_reconcile import ROOT, csvrows, require


def printed(token, value):
    clean = token.strip().replace("$","")
    if clean == "--":
        require(value in ("", None), f"unexpected undefined value, source {value}")
        return
    places = len(clean.split(".")[1]) if "." in clean else 0
    require(abs(float(clean)-float(value)) <= .5000001*10**(-places), f"printed {clean}, source {value}")


def audit_cycle(base):
    rows = csvrows(base/"tables/cells.csv")
    cells = {(r["cell"].split("-t")[0],r["arm"],r["metric"]):r for r in rows}
    pairs = {(r["cell"].split("-t")[0],r["right"],r["metric"]):r for r in csvrows(base/"tables/paired.csv")}
    text = (ROOT/"report/phase-b-cycle.tex").read_text(encoding="utf8")
    n = m = None
    main_count = paired_count = 0
    for line in text.splitlines():
        if "&" not in line:
            continue
        parts = [s.strip() for s in line.split("\\\\")[0].split("&")]
        if re.fullmatch(r"\d+/\d+",parts[0]):
            n,m = parts[0].split("/")
        if len(parts)==9 and parts[1] in ("Eviction","Balancing","Guard only","SRS"):
            arm = {"Eviction":"pre_drop","Balancing":"balancing","Guard only":"pressure","SRS":"srs50"}[parts[1]]
            values = []
            for metric in ("core.satisfaction","core.unfinished_fraction","core.restricted_wait",
                           "attempts_per_completion","swaps_per_completion","drops_per_completion"):
                r = cells[f"n{n}-m{m}",arm,metric]
                values.append(None if r["mean"]=="" else float(r["mean"])*(100 if metric in ("core.satisfaction","core.unfinished_fraction") else 1))
            values.append(12-int(cells[f"n{n}-m{m}",arm,"attempts_per_completion"]["n"]))
            for token, val in zip(parts[2:],values,strict=True):
                printed(token,val)
            main_count += 1
        elif len(parts)==4 and re.fullmatch(r"\d+/\d+",parts[0]):
            for value, comparator in zip(parts[1:],("balancing","pressure","srs50"),strict=True):
                row = pairs[f"n{n}-m{m}",comparator,"core.satisfaction"]
                for match, k in zip(re.findall(r"-?\d+\.\d+",value),("mean","lower","upper"),strict=True):
                    printed(match,100*float(row[k]))
            paired_count += 1
    require((main_count,paired_count)==(16,4),"missing printed rows")
    return {"cycle_operating_numbers":main_count*7,"cycle_paired_numbers":paired_count*9}


def audit_common(base):
    text = (ROOT/"report/phase-b-common.tex").read_text(encoding="utf8")
    stats = {(r["cell"],r["class"],r["arm"],r["metric"]):float(r["mean"]) if r["mean"] else None
             for r in csvrows(base/"cells.csv.gz")}
    by_arm = {"Balancing":"balancing","Guarded pressure":"guarded","Native Q-CAST":"qcast",
              "Guarded hybrid":"guarded_hybrid","Storage overlay":"overlay"}
    topology = None
    found = [0,0,0]
    diamond = "standard-diamond-m2-p0.5-t10"
    for line in text.splitlines():
        parts = [v.strip() for v in line.split(r"\\")[0].split("&")]
        if len(parts)==8 and parts[1].isdigit():
            topology = parts[0] or topology
            n = {"Chain":"standard-chain","Diamond":"standard-diamond","Eight-cycle":"sparse-cycle"}[topology]
            cell = f"{n}-m{parts[1]}-p0.5-t"+("inf" if "infty" in parts[2] else parts[2])
            for token,arm in zip(parts[3:],by_arm.values(),strict=True):
                printed(token,stats[cell,"all",arm,"throughput"])
            found[0] += 1
        if parts[0] not in by_arm:
            continue
        arm = by_arm[parts[0]]
        if len(parts)==7:
            metrics = ("service_nominal","cohort_finished_fraction","cohort_censored_wait",
                       "attempts_per_completion","swaps_per_completion")
            for token, metric in zip(parts[1:-1],metrics,strict=True):
                scale = 100 if metric in metrics[:2] else 1
                printed(token,scale*stats[diamond,"all",arm,metric])
            require(parts[-1]==f"{int(8*stats[diamond,'1,2',arm,'zero_service'])}/8",
                    f"unserved diagonal {arm}")
            found[1] += 1
        if len(parts)==4:
            for token, k in zip(parts[1:],("msg_messages","msg_bytes","msg_hops"),strict=True):
                printed(token,stats[diamond,"all",arm,k]/600)
            found[2] += 1
    require(found == [6,5,5], "missing common TeX rows")
    return {"common_service_rates":5*found[0],"diamond_performance_numbers":6*found[1],
            "diamond_message_numbers":3*found[2]}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("--evidence-root", type=Path, metavar="PATH", default=ROOT / "evidence" / "phase-b",
                        help="Phase B release directory containing the cycle and common tables")
    args=parser.parse_args()
    result = audit_cycle(args.evidence_root / "cycle")
    result.update(audit_common(args.evidence_root / "common"))
    with args.output.open("x",encoding="utf8") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
