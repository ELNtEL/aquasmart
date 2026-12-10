"""
Register AquaSmart in the noyau catalogue (run once).

  python register_noyau.py
      -> submits agent.manifest.json; the agent is then "in_review".
         Log in to the noyau as admin (/admin) and click Certifier then Publier.

  python register_noyau.py --admin-email prof@test.dz --admin-password ****
      -> submits, then certifies and publishes it in one go.

After that, a company logs in to the noyau, opens the Catalogue and clicks
Souscrire on AquaSmart. The noyau calls our /tenant/activate and the key shown
in "Mon compte" becomes the company's login for the AquaSmart dashboard.
"""
import argparse, json, os, urllib.parse, urllib.request, urllib.error

p = argparse.ArgumentParser()
p.add_argument("--noyau", default=os.environ.get("NOYAU_URL", "http://localhost:8000"))
p.add_argument("--manifest", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent.manifest.json"))
p.add_argument("--admin-email")
p.add_argument("--admin-password")
a = p.parse_args()
base = a.noyau.rstrip("/")


def call(method, path, body=None, token=None, form=False):
    headers = {}
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


m = json.load(open(a.manifest, encoding="utf-8"))
status, res = call("POST", "/agents/submit", {
    "slug": m["slug"], "name": m["name"], "version": m["version"],
    "description": m["description"], "filiere": m["filiere"], "category": m["category"],
    "developer_email": m["developer"]["email"], "team_name": m.get("team_name"),
    "base_url": m["endpoints"]["base_url"], "pricing_model": m.get("pricing_model", "flat_monthly"),
    "price": m.get("price", 0), "manifest": m,
    "produces": m.get("produces", []), "consumes": m.get("consumes", []),
})
print("submit:", status, res)
agent_id = res.get("agent_id") if isinstance(res, dict) else None

if not a.admin_email:
    print("\nNext: log in to", base + "/admin", "as admin, then Certifier and Publier AquaSmart.")
    raise SystemExit

status, tok = call("POST", "/auth/login", {"username": a.admin_email, "password": a.admin_password}, form=True)
if status != 200:
    raise SystemExit(f"admin login failed: {status} {tok}")
token = tok["access_token"]

if not agent_id:  # already submitted earlier: find it
    _, agents = call("GET", "/admin/agents", token=token)
    agent_id = next((x["id"] for x in agents if x["slug"] == m["slug"]), None)
    if not agent_id:
        raise SystemExit("agent not found in the noyau")

print("certify:", *call("POST", f"/admin/agents/{agent_id}/certify", token=token))
print("publish:", *call("POST", f"/admin/agents/{agent_id}/publish", token=token))
print("\nDone. A company can now subscribe to AquaSmart in", base + "/catalogue")
