"""Count tracker rows by status and write the counts block into UPGRADE_TRACKER.md."""
import re
import sys

STATUSES = ["IMPLEMENTED AND VERIFIED", "IMPLEMENTED BUT NOT LIVE VERIFIED", "PARTIALLY IMPLEMENTED",
            "NOT IMPLEMENTED", "BLOCKED BY INFRASTRUCTURE", "BLOCKED BY EXTERNAL CONFIGURATION"]
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
counts = {s: 0 for s in STATUSES}
for line in text.splitlines():
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    if len(cells) < 5 or cells[0] in ("Requirement", "---") or set(cells[1]) <= set("-"):
        continue
    status = next((s for s in STATUSES if cells[1].startswith(s)), None)
    if status:
        counts[status] += 1
total = sum(counts.values())
implemented = counts["IMPLEMENTED AND VERIFIED"] + counts["IMPLEMENTED BUT NOT LIVE VERIFIED"]
block = ["| Status | Rows |", "|---|---|"] + [f"| {s} | {n} |" for s, n in counts.items()] + [f"| **Total** | **{total}** |", "",
         f"* Implementation progress (implemented, verified or not, ÷ all rows): **{implemented}/{total} = {100 * implemented / total:.0f} %**; "
         f"partially implemented rows ({counts['PARTIALLY IMPLEMENTED']}) are not counted.",
         f"* Verification progress (verified on this machine ÷ all rows): **{counts['IMPLEMENTED AND VERIFIED']}/{total} = "
         f"{100 * counts['IMPLEMENTED AND VERIFIED'] / total:.0f} %**. Production-verified: **0** rows (nothing released).",
         "* The rows cover the V4 brief's sections 2–18; they are not weighted by effort, so these are row counts, "
         "not a measure of how much of the 65-section specification's work is done."]
new = re.sub(r"<!-- COUNTS -->.*?(?=\n## )", "<!-- COUNTS -->\n" + "\n".join(block) + "\n", text, flags=re.S)
open(path, "w", encoding="utf-8", newline="").write(new)
print("\n".join(block))
