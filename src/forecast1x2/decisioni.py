"""Decisioni automatiche sulle regole in prova: si prendono una volta sola, con la regola scritta prima.

Il registro è data/regole/decisioni.json: {regola: {verdict, decided_at, ...}}. Una regola decisa non si
riapre: una variante è una regola nuova (v2). Oggi:
  - tiri-v1 (shadow.py): a DECISION_N partite giocate, «ADOTTARE» o «SCARTARE»; se adottata, model.predict_all
    usa i tiri come xG con il peso congelato (SHOT_WEIGHT) quando non ci sono xG veri;
  - ricalibrazioni di stagione (ricalibrazione.py): ognuna scrive qui il suo esito.
"""
import json
from datetime import datetime, timezone

from .data import ROOT, write_atomic

FILE = ROOT / "data" / "regole" / "decisioni.json"


def load(path=None) -> dict:
    path = path or FILE
    return json.loads(path.read_text()) if path.exists() else {}


def adopted(rule: str, path=None) -> bool:
    return load(path).get(rule, {}).get("verdict") == "ADOTTARE"


def record(rule: str, outcome: dict, path=None) -> bool:
    """Write the decision of `rule` if it is not there yet. Returns True if it was written now."""
    path = path or FILE
    d = load(path)
    if rule in d:
        return False
    d[rule] = {**outcome, "decided_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(d, indent=1, ensure_ascii=False))
    return True


def check_shots(matches=None, path=None) -> str:
    """Run the tiri-v1 forward check; when its sample is complete, record the one decision. Returns a status line."""
    from .shadow import RULE, evaluate, load_register
    if RULE in load(path):
        return f"{RULE}: già deciso ({load(path)[RULE]['verdict']})"
    if matches is None:
        from .data import load_matches
        matches = load_matches()
    out = evaluate(load_register(), matches)
    if out["verdict"] in ("ADOTTARE", "SCARTARE"):
        record(RULE, {k: out[k] for k in ("verdict", "n", "diff", "ci95", "base", "shots") if k in out}, path)
        return f"{RULE}: DECISO {out['verdict']} su {out['n']} partite (differenza {out.get('diff', 0):+.5f})"
    return f"{RULE}: {out['verdict']}"
