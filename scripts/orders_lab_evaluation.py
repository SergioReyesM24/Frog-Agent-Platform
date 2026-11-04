"""Fixed, informational HTTP acceptance of the private orders laboratory.

Run through operator-owned loopback port-forwards. Evidence is immutable per ID
and stored outside Frog's demo-sum tables; no production evaluator API is added.
"""

import argparse
import hashlib
import html
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

CASES = (
    ("exact-discount", {"unit_price_cents": 1000, "quantity": 2, "discount_percent": 10}, 200, 1800),
    ("round-order-once", {"unit_price_cents": 333, "quantity": 3, "discount_percent": 10}, 200, 899),
    ("small-amount", {"unit_price_cents": 1, "quantity": 10, "discount_percent": 10}, 200, 9),
    ("no-discount", {"unit_price_cents": 333, "quantity": 3, "discount_percent": 0}, 200, 999),
    ("full-discount", {"unit_price_cents": 333, "quantity": 3, "discount_percent": 100}, 200, 0),
    ("negative-discount", {"unit_price_cents": 1000, "quantity": 1, "discount_percent": -1}, 422, None),
    ("excess-discount", {"unit_price_cents": 1000, "quantity": 1, "discount_percent": 101}, 422, None),
    ("boolean-quantity", {"unit_price_cents": 1000, "quantity": True, "discount_percent": 0}, 422, None),
)
SUITE = {"version": "orders-http-v1", "cases": CASES, "persistence_case": "same-reference-same-order-once-conflict-409",
         "repetitions": 1, "timeout_seconds": 30, "policy": "informational", "pass_threshold": 1.0}
SUITE_HASH = hashlib.sha256(json.dumps(SUITE, sort_keys=True).encode()).hexdigest()


def validate_target(endpoint, sha):
    url = urlsplit(endpoint)
    if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port or url.path or url.query or url.fragment or url.username:
        raise ValueError("Use an exact http://127.0.0.1:PORT operator-owned port-forward")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Expected revision must be a complete SHA")


def evaluate(endpoint, sha, evaluation_id):
    validate_target(endpoint, sha)
    started = time.monotonic()
    assertions = []
    state, reason = "PASS", "ALL_ASSERTIONS_PASSED"
    deadline = started + SUITE["timeout_seconds"]
    with httpx.Client(base_url=endpoint, trust_env=False, follow_redirects=False) as client:
        def request(method, path, payload=None):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise httpx.ReadTimeout("Evaluation deadline")
            with client.stream(method, path, json=payload, timeout=min(2, remaining)) as response:
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > 65536 or time.monotonic() >= deadline:
                        raise ValueError("Response exceeds acceptance budget")
                if response.status_code >= 500:
                    raise httpx.HTTPStatusError("Application unavailable", request=response.request, response=response)
                return response.status_code, json.loads(body)

        def check_revision():
            code, data = request("GET", "/deployment")
            if code != 200 or not isinstance(data, dict) or data.get("commit_sha") != sha or data.get("ready") is not True:
                raise ValueError("Revision or readiness is not verified")

        try:
            check_revision()
            for name, payload, expected_code, expected_total in CASES:
                check_revision()
                code, actual = request("POST", "/api/quote", payload)
                valid = isinstance(actual, dict)
                passed = valid and code == expected_code
                if expected_code == 200:
                    if not valid or actual.get("commit_sha") != sha:
                        raise ValueError("Quote revision is not verified")
                    passed = passed and type(actual.get("total_cents")) is int and actual.get("total_cents") == expected_total
                assertions.append({"case": name, "passed": passed, "expected_status": expected_code,
                                   "actual_status": code, "expected_total": expected_total,
                                   "actual_total": actual.get("total_cents") if valid else None})
            check_revision()
            payload = {"reference": "eval-" + evaluation_id, "unit_price_cents": 1000, "quantity": 2, "discount_percent": 10}
            first_code, first = request("POST", "/api/orders", payload)
            second_code, second = request("POST", "/api/orders", payload)
            conflict_code, _ = request("POST", "/api/orders", {**payload, "quantity": 3})
            listing_code, listing = request("GET", "/api/orders")
            if not all(isinstance(value, dict) and value.get("commit_sha") == sha for value in (first, second, listing)):
                raise ValueError("Persistence response revision is not verified")
            orders = listing.get("orders")
            passed = (first_code == second_code == listing_code == 200 and first == second
                      and first.get("total_cents") == 1800 and conflict_code == 409
                      and isinstance(orders, list) and sum(order.get("reference") == payload["reference"] for order in orders) == 1)
            assertions.append({"case": "persistent-idempotent-order", "passed": passed})
            check_revision()
            if any(not item["passed"] for item in assertions):
                state, reason = "FUNCTIONAL_FAILURE", "ASSERTION_FAILED"
        except httpx.TimeoutException:
            state, reason = "TIMEOUT", "HTTP_OR_EVALUATION_TIMEOUT"
        except httpx.HTTPError:
            state, reason = "INFRASTRUCTURE_FAILURE", "HTTP_UNAVAILABLE"
        except (ValueError, UnicodeError, TypeError, AttributeError):
            state, reason = "INCONCLUSIVE", "INVALID_RESPONSE_OR_REVISION"
    return {"id": evaluation_id, "repository": "SergioReyesM24/frog-orders-lab", "sha": sha,
            "suite": SUITE["version"], "suite_hash": SUITE_HASH, "policy": "informational",
            "approval_granted": False, "status": state, "reason": reason, "assertions": assertions,
            "passed": sum(item["passed"] for item in assertions), "total": len(CASES) + 1,
            "duration_seconds": round(time.monotonic() - started, 3)}


def compare(baseline, candidate):
    if any(row.get("suite_hash") != SUITE_HASH or row.get("repository") != "SergioReyesM24/frog-orders-lab" for row in (baseline, candidate)):
        raise ValueError("Repository or suite differs")
    if any(row["status"] not in {"PASS", "FUNCTIONAL_FAILURE"} or len(row["assertions"]) != len(CASES) + 1 for row in (baseline, candidate)):
        return {"verdict": "INCONCLUSIVE"}
    previous = {item["case"]: item["passed"] for item in baseline["assertions"]}
    current = {item["case"]: item["passed"] for item in candidate["assertions"]}
    if set(previous) != set(current):
        raise ValueError("Case sets differ")
    lost = [name for name in previous if previous[name] and not current[name]]
    gained = [name for name in previous if not previous[name] and current[name]]
    return {"verdict": "REGRESSION" if lost else "IMPROVEMENT" if gained else "UNCHANGED",
            "regressions": lost, "improvements": gained}


def markdown(result):
    rows = ["# Evaluación de pedidos", "", f"Resultado: **{result['status']}** · {result['passed']}/{result['total']} casos.",
            "", "Política informativa. No concede aprobación ni ejecuta merges.", "",
            f"Commit: `{result['sha']}`", f"Suite: `{result['suite']}` · `{result['suite_hash']}`", "",
            "| Caso | Resultado |", "|---|---|"]
    rows.extend(f"| {item['case']} | {'PASS' if item['passed'] else 'FAIL'} |" for item in result["assertions"])
    if "comparison" in result:
        rows.extend(["", f"Comparación: **{result['comparison']['verdict']}**",
                     f"Baseline: `{result['baseline_sha']}`"])
    rows.extend(["", "Evidencia histórica del intento; otro commit requiere otra evaluación."])
    return "\n".join(rows) + "\n"


def render_html(result):
    rows = "".join(
        f"<tr><td>{html.escape(item['case'])}</td><td>{'PASS' if item['passed'] else 'FAIL'}</td></tr>"
        for item in result["assertions"]
    )
    comparison = result.get("comparison", {}).get("verdict", "Sin comparación")
    return (
        '<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>Evaluación de pedidos</title><style>*{box-sizing:border-box}body{font:17px system-ui;background:#f3f5f1;color:#17352c;margin:0}'
        'main{max-width:900px;margin:3rem auto;padding:1.5rem}.card{background:white;border:1px solid #d5dfd7;border-radius:16px;padding:1.5rem}'
        'h1{font-size:2rem}code{overflow-wrap:anywhere}table{width:100%;border-collapse:collapse}td,th{padding:.8rem .4rem;text-align:left;border-bottom:1px solid #ddd}'
        '.score{font-size:2rem;font-weight:700}small{display:block;margin:1rem 0;overflow-wrap:anywhere}</style>'
        '<main><small>FROG · LABORATORIO DE EVALUACIÓN</small><h1>Evaluación de pedidos</h1><section class="card">'
        f'<p class="score">{result["passed"]}/{result["total"]} casos</p><p>{html.escape(result["status"])} · {html.escape(comparison)}</p>'
        '<p>Resultado informativo. No concede aprobación ni ejecuta merges.</p>'
        f'<p>Commit evaluado<br><code>{html.escape(result["sha"])}</code></p>'
        '<table><thead><tr><th>Caso</th><th>Resultado</th></tr></thead><tbody>' + rows + '</tbody></table>'
        f'<small>Suite: {html.escape(result["suite"])}<br>Hash: {html.escape(result["suite_hash"])}</small></section>'
        '<p>Evidencia histórica del intento; otro commit requiere otra evaluación.</p></main></html>'
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", args.id):
        parser.error("Use an evaluation ID of 1–60 letters, digits, _ or -")
    validate_target(args.endpoint, args.sha)
    # Exclusive admission prevents retries from silently rerunning side effects.
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / (args.id + ".json")
    admitted = path.with_suffix(".request.json")
    request = {"endpoint": args.endpoint, "sha": args.sha, "suite_hash": SUITE_HASH,
               "baseline": str(args.baseline.resolve()) if args.baseline else None}
    baseline = json.loads(args.baseline.read_text()) if args.baseline else None
    if path.exists():
        if json.loads(admitted.read_text()) != request:
            raise ValueError("ID already belongs to another request")
        result = json.loads(path.read_text())
    else:
        with admitted.open("x", encoding="utf-8") as handle:
            json.dump(request, handle, indent=2)
        result = evaluate(args.endpoint, args.sha, args.id)
        if baseline is not None:
            result["comparison"] = compare(baseline, result)
            result["baseline_sha"] = baseline["sha"]
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, indent=2), encoding="utf-8")
        temporary.replace(path)
    report = markdown(result)
    path.with_suffix(".md").write_text(report, encoding="utf-8")
    path.with_suffix(".html").write_text(render_html(result), encoding="utf-8")
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
