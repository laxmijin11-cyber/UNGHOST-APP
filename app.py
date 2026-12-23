"""Unghost: proposals that close. NO AI inside. Claude writes via MCP; this app stores, hosts, tracks, follows up."""
import os, json, sqlite3, secrets, time, contextvars, html
from datetime import datetime, timedelta
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, RedirectResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

DB = os.environ.get("UNGHOST_DB", "unghost.db")
BASE = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
cur_key = contextvars.ContextVar("cur_key", default=None)
esc = html.escape

def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c

def init():
    c = db()
    c.executescript("""
    create table if not exists users(key text primary key, created real);
    create table if not exists proposals(id integer primary key autoincrement, owner text, slug text unique, title text,
      client_name text, client_email text, summary text, sections text, items text, currency text, valid_until text,
      status text default 'draft', views integer default 0, first_viewed real, accepted_by text, accepted_at real,
      follow_at text, follow_note text, created real);
    create table if not exists comments(id integer primary key autoincrement, pid integer, who text, body text, at real);
    """)
    c.commit(); c.close()
init()

def money(items, cur):
    t = sum(float(i.get("qty",1))*float(i.get("unit_price",0)) for i in items)
    return t, f"{cur} {t:,.2f}"

def row_to_dict(r):
    d = dict(r); d["sections"]=json.loads(d["sections"] or "[]"); d["items"]=json.loads(d["items"] or "[]"); return d

def need_key():
    k = cur_key.get()
    c = db(); ok = k and c.execute("select 1 from users where key=?", (k,)).fetchone(); c.close()
    if not ok: raise ValueError("Invalid or missing key. Use the MCP link from your Unghost dashboard.")
    return k

# ---------------- MCP tools ----------------
mcp = FastMCP("Unghost", stateless_http=True, json_response=True,
              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
mcp.settings.streamable_http_path = "/"

@mcp.tool()
def create_proposal(title: str, client_name: str, summary: str, sections: list[dict], line_items: list[dict],
                    client_email: str = "", currency: str = "USD", valid_days: int = 14, follow_up_in_days: int = 3) -> dict:
    """Save a proposal you have written. sections = [{"heading","body"}]; line_items = [{"description","qty","unit_price"}].
    Returns a public link to send to the client and an edit link for the owner. Auto-schedules a follow-up reminder."""
    k = need_key(); slug = secrets.token_urlsafe(6)
    until = (datetime.utcnow()+timedelta(days=valid_days)).strftime("%Y-%m-%d")
    fu = (datetime.utcnow()+timedelta(days=follow_up_in_days)).strftime("%Y-%m-%d")
    c = db(); cur = c.execute("insert into proposals(owner,slug,title,client_name,client_email,summary,sections,items,currency,valid_until,status,follow_at,created) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (k,slug,title,client_name,client_email,summary,json.dumps(sections),json.dumps(line_items),currency,until,"sent",fu,time.time()))
    pid = cur.lastrowid; c.commit(); c.close()
    return {"id":pid,"client_link":f"{BASE}/p/{slug}","edit_link":f"{BASE}/edit/{k}/{pid}","valid_until":until,"follow_up_on":fu}

@mcp.tool()
def list_proposals() -> list[dict]:
    """List all proposals with status, views, and total."""
    k = need_key(); c = db(); rs = c.execute("select * from proposals where owner=? order by id desc",(k,)).fetchall(); c.close()
    out=[]
    for r in rs:
        d=row_to_dict(r); out.append({"id":d["id"],"title":d["title"],"client":d["client_name"],"status":d["status"],"views":d["views"],
            "total":money(d["items"],d["currency"])[1],"link":f"{BASE}/p/{d['slug']}","follow_up_on":d["follow_at"]})
    return out

@mcp.tool()
def get_proposal(id: int) -> dict:
    """Get one proposal in full, including client comments and acceptance."""
    k = need_key(); c = db(); r = c.execute("select * from proposals where owner=? and id=?",(k,id)).fetchone()
    if not r: raise ValueError("Not found")
    cm = [dict(x) for x in c.execute("select who,body,at from comments where pid=?",(id,))]; c.close()
    d=row_to_dict(r); d["comments"]=cm; d.pop("owner"); return d

@mcp.tool()
def update_proposal(id: int, title: str = "", summary: str = "", sections: list[dict] | None = None,
                    line_items: list[dict] | None = None, valid_days: int = 0) -> str:
    """Revise a proposal. Client link stays the same."""
    k = need_key(); c = db(); r = c.execute("select * from proposals where owner=? and id=?",(k,id)).fetchone()
    if not r: raise ValueError("Not found")
    if title: c.execute("update proposals set title=? where id=?",(title,id))
    if summary: c.execute("update proposals set summary=? where id=?",(summary,id))
    if sections is not None: c.execute("update proposals set sections=? where id=?",(json.dumps(sections),id))
    if line_items is not None: c.execute("update proposals set items=? where id=?",(json.dumps(line_items),id))
    if valid_days: c.execute("update proposals set valid_until=? where id=?",((datetime.utcnow()+timedelta(days=valid_days)).strftime("%Y-%m-%d"),id))
    c.commit(); c.close(); return "Updated. Client link now shows the new version."

@mcp.tool()
def due_followups() -> list[dict]:
    """Proposals needing follow-up today."""
    k = need_key(); today = datetime.utcnow().strftime("%Y-%m-%d"); c = db()
    rs = c.execute("select * from proposals where owner=? and status in ('sent','viewed') and follow_at<=? order by follow_at",(k,today)).fetchall(); c.close()
    return [{"id":r["id"],"title":r["title"],"client":r["client_name"],"email":r["client_email"],"views":r["views"],"status":r["status"],
             "link":f"{BASE}/p/{r['slug']}","due":r["follow_at"]} for r in rs]

@mcp.tool()
def schedule_followup(id: int, in_days: int, note: str = "") -> str:
    """Set next follow-up date and save drafted nudge."""
    k = need_key(); c = db()
    c.execute("update proposals set follow_at=?, follow_note=? where owner=? and id=?",((datetime.utcnow()+timedelta(days=in_days)).strftime("%Y-%m-%d"),note,k,id))
    c.commit(); c.close(); return f"Next follow-up in {in_days} days."

# ---------------- UPGRADED UI ----------------
CSS = """<style>
:root{--ink:#0f172a;--mut:#64748b;--acc:#4f46e5;--acc2:#6366f1;--bg:#f8fafc;--line:#e2e8f0;--ok:#059669;--warn:#d97706}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.w{max-width:920px;margin:0 auto;padding:32px 20px}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:24px}
.logo{font-weight:800;font-size:22px;letter-spacing:-.5px;color:var(--acc)}
.logo span{color:var(--ink)}
h1{font-size:32px;margin:.2em 0;letter-spacing:-.5px}
h2{font-size:20px;margin:1.6em 0 .4em}
.card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:22px;margin:14px 0;box-shadow:0 1px 2px rgba(0,0,0,.03)}
.grid{display:grid;gap:14px}
table{width:100%;border-collapse:collapse}td,th{padding:10px;border-bottom:1px solid var(--line);text-align:left}
td.r,th.r{text-align:right}
.btn{background:var(--acc);color:#fff;border:0;padding:12px 20px;border-radius:9px;font-size:15px;font-weight:600;cursor:pointer;text-decoration:none;display:inline-block}
.btn:hover{background:var(--acc2)}
.btn-sm{padding:7px 13px;font-size:13px;border-radius:7px}
.btn-ghost{background:#fff;color:var(--ink);border:1px solid var(--line)}
input,textarea{width:100%;padding:11px;border:1px solid #cbd5e1;border-radius:9px;font:inherit;margin:4px 0 12px;background:#fff}
textarea{min-height:90px}
label{font-size:13px;font-weight:600;color:var(--mut)}
.tag{font-size:11px;padding:3px 10px;border-radius:99px;background:#eef2ff;color:var(--acc);font-weight:700;text-transform:uppercase;letter-spacing:.3px}
.tag.acc{background:#ecfdf5;color:var(--ok)}
.tag.viewed{background:#fef3c7;color:var(--warn)}
.mut{color:var(--mut);font-size:14px}
.warnbox{background:#fffbeb;border-color:#fde68a}
.hero{background:linear-gradient(135deg,#4f46e5,#7c3aed);color:#fff;border-radius:18px;padding:40px 28px;margin-bottom:20px}
.hero h1{color:#fff;font-size:36px}
.hero p{color:#e0e7ff;font-size:17px}
.hero .btn{background:#fff;color:var(--acc);margin-top:10px}
.prop-row{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
.prop-actions{display:flex;gap:8px;flex-wrap:wrap}
.mcp-box{background:#0f172a;color:#a5f3fc;padding:12px;border-radius:9px;font-family:monospace;font-size:13px;overflow-x:auto}
</style>"""

def page(t, body):
    return HTMLResponse(f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>{esc(t)} — Unghost</title>{CSS}</head><body><div class=w><div class=top><div class=logo>Un<span>ghost</span></div><span class=mut>Proposals that close</span></div>{body}</div></body></html>")

def render_body(d):
    secs = "".join(f"<h2>{esc(s.get('heading',''))}</h2><p>{esc(s.get('body','')).replace(chr(10),'<br>')}</p>" for s in d["sections"])
    rows = "".join(f"<tr><td>{esc(str(i.get('description','')))}</td><td class=r>{i.get('qty',1)}</td><td class=r>{float(i.get('unit_price',0)):,.2f}</td><td class=r>{float(i.get('qty',1))*float(i.get('unit_price',0)):,.2f}</td></tr>" for i in d["items"])
    tot = money(d["items"], d["currency"])[1]
    return f"<p class=mut>Prepared for <b>{esc(d['client_name'])}</b> · valid until {esc(d['valid_until'])}</p><h1>{esc(d['title'])}</h1><p>{esc(d['summary'])}</p>{secs}<h2>Investment</h2><table><tr><th>Item</th><th class=r>Qty</th><th class=r>Price</th><th class=r>Amount</th></tr>{rows}<tr><td colspan=3><b>Total</b></td><td class=r><b>{esc(tot)}</b></td></tr></table>"

async def home(req):
    return page("Home", """
    <div class=hero>
      <h1>Proposals that close themselves.</h1>
      <p>Ask your own Claude to write the proposal. Unghost hosts it, tracks when the client reads it, collects the sign-off, and reminds you to follow up.</p>
      <form method=post action=/signup><button class=btn>Create my free account</button></form>
    </div>
    <div class=card>
      <b>How it works</b>
      <p class=mut style="margin-bottom:0">Claude → Settings → Connectors → Add custom connector → paste your MCP link. Then ask Claude: <i>"Create a proposal for Acme Corp for a website redesign at $5000."</i> It appears in your dashboard, ready to share.</p>
    </div>
    <p class=mut style="text-align:center">No AI runs inside Unghost. Your own Claude plan does the writing.</p>
    """)

async def signup(req):
    k = secrets.token_urlsafe(18); c = db(); c.execute("insert into users values(?,?)",(k,time.time())); c.commit(); c.close()
    return RedirectResponse(f"/d/{k}", 303)

def owner_ok(k):
    c=db(); ok=c.execute("select 1 from users where key=?",(k,)).fetchone(); c.close(); return ok

async def dashboard(req):
    k = req.path_params["key"]
    if not owner_ok(k): return PlainTextResponse("Not found",404)
    c = db(); rs = c.execute("select * from proposals where owner=? order by id desc",(k,)).fetchall(); c.close()
    today = datetime.utcnow().strftime("%Y-%m-%d"); items=""
    for r in rs:
        d=row_to_dict(r); due = d["status"] in("sent","viewed") and d["follow_at"] and d["follow_at"]<=today
        tag_cls = "acc" if d["status"]=="accepted" else ("viewed" if d["status"]=="viewed" else "")
        note = f"<div class='card warnbox' style='margin:10px 0 0'><b>Follow up due:</b> {esc(d['follow_note'] or 'Ask Claude: “write a follow-up for '+d['client_name']+'”')}</div>" if due else ""
        items += f"""<div class=card>
        <div class=prop-row>
          <div>
            <span class="tag {tag_cls}">{d['status']}</span>
            <b style="margin-left:8px">{esc(d['title'])}</b> <span class=mut>· {esc(d['client_name'])}</span>
            <div class=mut style="margin-top:6px">{d['views']} views · {money(d['items'],d['currency'])[1]} · follow-up {esc(d['follow_at'] or '—')}</div>
          </div>
          <div class=prop-actions>
            <a class="btn btn-sm" href="/p/{d['slug']}">Client link</a>
            <a class="btn btn-sm btn-ghost" href="/edit/{k}/{d['id']}">Edit</a>
          </div>
        </div>{note}</div>"""
    mcp_url = f"{BASE}/k/{k}/mcp"
    return page("Dashboard", f"""<h1>Your proposals</h1>
    <div class=card><b>Connect Claude</b>
    <p class=mut>Claude → Settings → Connectors → Add custom connector → paste:</p>
    <div class=mcp-box onclick="window.getSelection().selectAllChildren(this)">{esc(mcp_url)}</div></div>
    {items or '<div class=card><p class=mut style="margin:0">No proposals yet. Ask Claude to create one.</p></div>'}""")

async def edit(req):
    k, pid = req.path_params["key"], int(req.path_params["id"])
    if not owner_ok(k): return PlainTextResponse("Not found",404)
    c = db(); r = c.execute("select * from proposals where owner=? and id=?",(k,pid)).fetchone()
    if not r: return PlainTextResponse("Not found",404)
    if req.method=="POST":
        f = await req.form()
        secs=[]
        for blk in f["sections"].split("\n\n"):
            if blk.strip():
                h,_,b = blk.partition("\n"); secs.append({"heading":h.strip().lstrip("# "),"body":b.strip()})
        items=[]
        for ln in f["items"].splitlines():
            p=[x.strip() for x in ln.split("|")]
            if len(p)==3 and p[0]:
                try: items.append({"description":p[0],"qty":float(p[1]),"unit_price":float(p[2])})
                except ValueError: pass
        c.execute("update proposals set title=?,summary=?,client_name=?,sections=?,items=? where id=?",(f["title"],f["summary"],f["client_name"],json.dumps(secs),json.dumps(items),pid))
        c.commit(); c.close(); return RedirectResponse(f"/d/{k}",303)
    d=row_to_dict(r); c.close()
    st="\n\n".join(f"{s['heading']}\n{s['body']}" for s in d["sections"]); it="\n".join(f"{i['description']} | {i['qty']} | {i['unit_price']}" for i in d["items"])
    return page("Edit", f"""<h1>Edit proposal</h1>
    <form method=post class=card>
      <label>Title</label><input name=title value='{esc(d['title'])}'>
      <label>Client</label><input name=client_name value='{esc(d['client_name'])}'>
      <label>Summary</label><textarea name=summary>{esc(d['summary'])}</textarea>
      <label>Sections (heading on first line, blank line between sections)</label><textarea name=sections style='min-height:220px'>{esc(st)}</textarea>
      <label>Line items (description | qty | unit price)</label><textarea name=items>{esc(it)}</textarea>
      <button class=btn>Save changes</button> <a class="btn btn-ghost" href='/d/{k}'>Cancel</a>
    </form>""")

async def public(req):
    slug = req.path_params["slug"]; c = db(); r = c.execute("select * from proposals where slug=?",(slug,)).fetchone()
    if not r: return PlainTextResponse("Not found",404)
    d=row_to_dict(r)
    if req.method=="POST":
        f = await req.form()
        if f.get("action")=="accept" and d["status"]!="accepted" and f.get("name","").strip():
            c.execute("update proposals set status='accepted',accepted_by=?,accepted_at=? where id=?",(f["name"].strip(),time.time(),d["id"]))
        elif f.get("action")=="comment" and f.get("body","").strip():
            c.execute("insert into comments(pid,who,body,at) values(?,?,?,?)",(d["id"],f.get("name","Client"),f["body"].strip(),time.time()))
        c.commit(); c.close(); return RedirectResponse(f"/p/{slug}",303)
    if req.query_params.get("preview")!="1":
        c.execute("update proposals set views=views+1, first_viewed=coalesce(first_viewed,?), status=case when status='sent' then 'viewed' else status end where id=?",(time.time(),d["id"])); c.commit()
    cm = c.execute("select * from comments where pid=? order by id",(d["id"],)).fetchall(); c.close()
    body = render_body(d)
    if d["status"]=="accepted":
        body += f"<div class=card style='border-color:#86efac;background:#f0fdf4'><b>Accepted</b> by {esc(d['accepted_by'])} on {datetime.utcfromtimestamp(d['accepted_at']).strftime('%d %b %Y')}. Thank you.</div>"
    else:
        body += "<form method=post class=card><b>Ready to go?</b><input name=name placeholder='Type your full name to accept'><input type=hidden name=action value=accept><button class=btn>Accept proposal</button></form>"
    body += "<h2>Questions</h2>" + ("".join(f"<div class=card><b>{esc(x['who'])}</b><br>{esc(x['body'])}</div>" for x in cm) or "<p class=mut>No questions yet.</p>")
    body += "<form method=post class=card><input type=hidden name=action value=comment><input name=name placeholder='Your name'><textarea name=body placeholder='Ask a question or request a change'></textarea><button class=btn>Send</button></form>"
    body += "<p class=mut style='text-align:center;margin-top:30px'>Sent with <a href='/'>Unghost</a></p>"
    return page(d["title"], body)

async def health(req): return JSONResponse({"ok":True})

web = Starlette(routes=[
    Route("/", home),
    Route("/signup", signup, methods=["POST"]),
    Route("/d/{key}", dashboard),
    Route("/edit/{key}/{id:int}", edit, methods=["GET","POST"]),
    Route("/p/{slug}", public, methods=["GET","POST"]),
    Route("/health", health)
])

mcp_app = mcp.streamable_http_app()

class Router:
    async def __call__(s, scope, receive, send):
        if scope["type"]=="lifespan":
            async with mcp_app.router.lifespan_context(mcp_app):
                while True:
                    m = await receive()
                    if m["type"]=="lifespan.startup": await send({"type":"lifespan.startup.complete"})
                    elif m["type"]=="lifespan.shutdown": await send({"type":"lifespan.shutdown.complete"}); return
        p = scope.get("path","")
        if scope["type"]=="http" and p.startswith("/k/"):
            parts = p.split("/")
            if len(parts)>=4 and parts[3]=="mcp":
                cur_key.set(parts[2]); scope = dict(scope); scope["path"]="/"+"/".join(parts[4:]); scope["raw_path"]=scope["path"].encode()
                return await mcp_app(scope, receive, send)
        return await web(scope, receive, send)

app = Router()
