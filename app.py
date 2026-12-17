from contextlib import asynccontextmanager, contextmanager
from datetime import date
from pathlib import Path
import sqlite3
from typing import Iterator, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

DB_PATH = Path(__file__).with_name("caixa.db")


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize() -> None:
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS entries (
            id INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            category TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('income', 'expense')),
            amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
            due_date TEXT NOT NULL,
            paid INTEGER NOT NULL DEFAULT 0 CHECK(paid IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        if conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO entries(description, category, kind, amount_cents, due_date, paid) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("Venda balcão", "Vendas", "income", 189900, date.today().isoformat(), 1),
                    ("Internet", "Operação", "expense", 12990, date.today().isoformat(), 0),
                    ("Manutenção bancada", "Serviços", "income", 75000, date.today().isoformat(), 0),
                ],
            )


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize()
    yield


app = FastAPI(title="Fluxo de Caixa", version="0.1.0", lifespan=lifespan)


class EntryInput(BaseModel):
    description: str = Field(min_length=2, max_length=120)
    category: str = Field(min_length=2, max_length=60)
    kind: Literal["income", "expense"]
    amount_cents: int = Field(gt=0, le=1_000_000_000)
    due_date: date


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    return PAGE


@app.get("/api/entries")
def entries():
    with db() as conn:
        rows = conn.execute("SELECT * FROM entries ORDER BY due_date, id DESC").fetchall()
    return [dict(row) for row in rows]


@app.get("/api/summary")
def summary():
    with db() as conn:
        row = conn.execute("""
            SELECT
              COALESCE(SUM(CASE WHEN kind='income' AND paid=1 THEN amount_cents WHEN kind='expense' AND paid=1 THEN -amount_cents ELSE 0 END),0) AS actual,
              COALESCE(SUM(CASE WHEN kind='income' THEN amount_cents ELSE -amount_cents END),0) AS projected,
              COALESCE(SUM(CASE WHEN kind='income' AND paid=0 THEN amount_cents ELSE 0 END),0) AS receivable,
              COALESCE(SUM(CASE WHEN kind='expense' AND paid=0 THEN amount_cents ELSE 0 END),0) AS payable
            FROM entries
        """).fetchone()
    return dict(row)


@app.post("/api/entries", status_code=201)
def create_entry(payload: EntryInput):
    with db() as conn:
        cursor = conn.execute(
            "INSERT INTO entries(description, category, kind, amount_cents, due_date) VALUES (?, ?, ?, ?, ?)",
            (payload.description.strip(), payload.category.strip(), payload.kind, payload.amount_cents, payload.due_date.isoformat()),
        )
        row = conn.execute("SELECT * FROM entries WHERE id=?", (cursor.lastrowid,)).fetchone()
    return dict(row)


@app.patch("/api/entries/{entry_id}/paid")
def mark_paid(entry_id: int):
    with db() as conn:
        cursor = conn.execute("UPDATE entries SET paid=1 WHERE id=?", (entry_id,))
        if cursor.rowcount == 0:
            raise HTTPException(404, "Lançamento não encontrado.")
        row = conn.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
    return dict(row)


PAGE = """<!doctype html><html lang='pt-BR'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Fluxo de Caixa</title>
<style>body{font:15px system-ui;margin:0;background:#f3f6fa;color:#20314a}main{max-width:1000px;margin:40px auto;padding:0 18px}h1{margin-bottom:4px}.muted{color:#718096}.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:24px 0}.card,section{background:white;border:1px solid #e2e8f0;border-radius:10px;padding:18px}.value{font-size:22px;font-weight:700;margin-top:7px}form{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}input,select,button{padding:10px;border:1px solid #d9e0e9;border-radius:6px;background:white}button{cursor:pointer;background:#4569df;color:white;border-color:#4569df}table{width:100%;border-collapse:collapse;margin-top:14px}th,td{text-align:left;padding:11px 8px;border-bottom:1px solid #edf0f4}.income{color:#168a68}.expense{color:#ce5a5f}@media(max-width:700px){.cards{grid-template-columns:repeat(2,1fr)}}</style>
<main><h1>Fluxo de caixa</h1><p class='muted'>Veja o saldo atual e antecipe contas a pagar e receber.</p><div class='cards'><div class='card'>Saldo realizado<div class='value' id='actual'>—</div></div><div class='card'>Saldo projetado<div class='value' id='projected'>—</div></div><div class='card'>A receber<div class='value' id='receivable'>—</div></div><div class='card'>A pagar<div class='value' id='payable'>—</div></div></div><section><h2>Novo lançamento</h2><form id='form'><input name='description' placeholder='Descrição' required><input name='category' placeholder='Categoria' required><select name='kind'><option value='income'>Entrada</option><option value='expense'>Saída</option></select><input name='amount' type='number' min='0.01' step='0.01' placeholder='Valor R$' required><input name='due_date' type='date' required><button>Registrar</button></form><table><thead><tr><th>Descrição</th><th>Tipo</th><th>Valor</th><th>Vencimento</th><th>Situação</th><th></th></tr></thead><tbody id='rows'></tbody></table></section></main>
<script>const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));const money=n=>new Intl.NumberFormat('pt-BR',{style:'currency',currency:'BRL'}).format(n/100);async function api(u,o){let r=await fetch(u,{...o,headers:{'Content-Type':'application/json',...(o?.headers||{})}}),d=await r.json();if(!r.ok)throw Error(d.detail||'Erro');return d}async function load(){let [a,s]=await Promise.all([api('/api/entries'),api('/api/summary')]);for(let k of ['actual','projected','receivable','payable'])document.querySelector('#'+k).textContent=money(s[k]);rows.innerHTML=a.map(x=>`<tr><td>${esc(x.description)}<br><small>${esc(x.category)}</small></td><td class='${x.kind}'>${x.kind==='income'?'Entrada':'Saída'}</td><td>${money(x.amount_cents)}</td><td>${esc(x.due_date)}</td><td>${x.paid?'Pago':'Pendente'}</td><td>${x.paid?'':`<button onclick='pay(${x.id})'>Marcar pago</button>`}</td></tr>`).join('')}async function pay(id){try{await api('/api/entries/'+id+'/paid',{method:'PATCH'});load()}catch(e){alert(e.message)}}document.querySelector('#form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{await api('/api/entries',{method:'POST',body:JSON.stringify({description:f.get('description'),category:f.get('category'),kind:f.get('kind'),amount_cents:Math.round(Number(f.get('amount'))*100),due_date:f.get('due_date')})});e.target.reset();load()}catch(err){alert(err.message)}};load();</script></html>"""
