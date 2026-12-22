"""League broadcast cards using the current site's navy, blue and gold identity."""
from __future__ import annotations

import re

from . import brand as B
from .canvas import Frame, load_mark
from .payloads import alt_text

SIZES = B.SIZES


def _base(size, kicker, title, sub, payload):
    f = Frame(size)
    y = f.header(kicker, title, sub)
    f.footer(_footer(payload))
    return f, y


def _footer(p):
    logged = p.get("games_logged")
    data = "Recorded league data" if logged is None else f"{logged} logged game{'s' if logged != 1 else ''}"
    return f"PACT NETWORK     /     {p.get('season_label') or ''}     /     {data}"


def _card(f, x, y, w, h, fill=B.WHITE):
    f.rounded((x, y, x+w, y+h), B.LINE, 13)
    f.rounded((x+1, y+1, x+w-1, y+h-1), fill, 12)


def _right(f, s, right, y, width, size, *, fill=B.INK, bold=True):
    s = str(s)
    while size > 16 and f.measure(s, size, bold)[0] > width:
        size -= 1
    w = min(width, f.measure(s, size, bold)[0])
    f.fit(s, right-w, y, width, size, bold=bold, fill=fill)


def _paragraph(f, s, x, y, w, end, size, fill=B.MUTED):
    step = int(size*1.42)
    count = max(0, (end-y)//step)
    if count:
        for line in f.wrap(str(s), w, size, max_lines=count):
            f.fit(line, x, y, w, size, bold=False, fill=fill)
            y += step
    return y


def render_game(p, size="poster"):
    sides = p.get("sides") or []
    if len(sides) < 2:
        raise ValueError("Need two teams")
    a,b = sides[:2]
    champ = p.get("kind") == "championship"
    title = p.get("label") or "Final"
    if champ:
        title = f"{B.short_team(max(sides,key=lambda s:s['pts'])['team'])} wins the title"
    kicker = "Championship" if champ else ("Playoffs · Final" if p.get("playoff") or p.get("kind")=="series" else "Final score")
    f,y = _base(size,kicker,title," · ".join(filter(None,[p.get("season_label"),p.get("date")])),p)
    c,m = f.compact,f.margin
    gap = 16 if c else 20
    w = (f.w-2*m-gap)//2
    h = 164 if c else 318
    for i,s in enumerate((a,b)):
        x = m+i*(w+gap)
        won = s["pts"] > sides[1-i]["pts"]
        _card(f,x,y,w,h)
        f.draw.rectangle((x+14,y+13,x+19,y+h-13),fill=B.GOLD if won else B.LINE)
        mark = 54 if c else 97
        f.paste_mark(load_mark(s["team"],(mark,mark)),(x+32,y+15 if c else y+30))
        f.fit(B.short_team(s["team"]),x+mark+46,y+23 if c else y+43,w-mark-65,29 if c else 37)
        f.fit(str(s["pts"]),x+32,y+65 if c else y+137,w-64,72 if c else 132)
        if won:
            _right(f,"WINNER",x+w-20,y+h-(34 if c else 49),w//2,16 if c else 23,fill=B.GREEN)
    y += h+gap
    if p.get("series"):
        s=p["series"]
        f.fit(f"{B.short_team(s.get('a') or a['team'])} {s.get('wa',0)}–{s.get('wb',0)} {B.short_team(s.get('b') or b['team'])} · {s.get('round') or 'Playoff series'}",m,y,f.w-2*m,20 if c else 28,fill=B.MUTED)
        y+=35 if c else 50
    potg=p.get("potg") or {}
    if potg.get("name"):
        h=108 if c else 206
        f.rounded((m,y,f.w-m,y+h),B.NAVY,13)
        f.text("PLAYER OF THE GAME",m+22,y+12 if c else y+22,15 if c else 23,bold=True,fill=B.GOLD)
        f.fit(potg["name"],m+22,y+35 if c else y+61,f.w-2*m-(230 if c else 285),32 if c else 46,fill=B.WHITE)
        _right(f,f"{potg.get('gs','–')} GS",f.w-m-22,y+35 if c else y+61,180 if c else 230,30 if c else 43,fill=B.BLUE)
        f.fit(potg.get("line") or "",m+22,y+77 if c else y+137,f.w-2*m-44,19 if c else 30,bold=False,fill=B.WHITE)
        y+=h+16
    if not c:
        standouts=[s for s in p.get("standouts",[]) if s.get("name")!=potg.get("name")]
        if standouts:
            f.text("STANDOUT PERFORMANCES",m,y,23,bold=True)
            y+=40
            for s in standouts[:3]:
                _card(f,m,y,f.w-2*m,74)
                f.fit(s["name"],m+18,y+12,(f.w-2*m)//2-28,25)
                _right(f,s.get("line",""),f.w-m-18,y+18,(f.w-2*m)//2-30,23,fill=B.MUTED)
                y+=84
    _paragraph(f,p.get("recap") or "",m,y,f.w-2*m,f.content_end,16 if c else 24)
    return f


def render_transaction(p,size="poster"):
    team=p.get("team") or "League"
    kind=str(p.get("tx_kind") or "Transaction").upper()
    others=[t for t in p.get("teams",[]) if t and t!=team]
    partner=others[0] if kind=="TRADE" and len(others)==1 else None
    f,y=_base(size,"Confirmed transaction",kind," · ".join(filter(None,[p.get("season_label"),p.get("date")])),p)
    c,m=f.compact,f.margin
    h=155 if c else 345
    _card(f,m,y,f.w-2*m,h)
    mark=100 if c else 220
    if partner:  # both teams, so the names don't read as one team's
        pair=66 if c else 150
        for i,t in enumerate((team,partner)):
            f.paste_mark(load_mark(t,(pair,pair)),(m+20+(mark-pair)//2,y+(h-2*pair)//3+i*(pair+(h-2*pair)//3)))
    else:
        f.paste_mark(load_mark(team,(mark,mark)),(m+20,y+(h-mark)//2))
    x=m+mark+42
    width=f.w-m-x-24
    label=f"{B.short_team(team)} and {B.short_team(partner)}" if partner else B.short_team(team)
    f.fit(label,x,y+18 if c else y+42,width,22 if c else 34,fill=B.MUTED)
    names=", ".join(p.get("who") or []) or "Confirmed move"
    y0=y+52 if c else y+110
    y0=_paragraph(f,names,x,y0,width,y+h-12,32 if c else 47,fill=B.INK)
    if p.get("deal"):
        f.fit(p["deal"],x,y0,width,19 if c else 27,fill=B.MUTED)
    y+=h+24
    note=p.get("note") or ""
    if note:
        f.text("RECORDED DETAILS",m,y,16 if c else 24,bold=True)
        y+=30 if c else 44
        y=_paragraph(f,note,m,y,f.w-2*m,f.content_end-(30 if c else 44),22 if c else 32,fill=B.INK)
    if others and not partner:
        f.fit("Also involved: "+", ".join(B.short_team(t) for t in others),m,y+6,f.w-2*m,17 if c else 26,bold=False,fill=B.MUTED)
    return f


def _stock(f,y,p):
    c,m=f.compact,f.margin
    gap=16 if c else 22
    w=(f.w-2*m-gap)//2
    rh=59 if c else 140
    for i,(key,label,color,tint) in enumerate((("up","STOCK UP",B.GREEN,B.GREEN_BG),("down","STOCK DOWN",B.RED,B.RED_BG))):
        x=m+i*(w+gap)
        f.rounded((x,y,x+w,y+(35 if c else 61)),tint,10)
        f.text(label,x+14,y+(7 if c else 16),18 if c else 27,bold=True,fill=color)
        pos=y+(42 if c else 73)
        for item in (p.get(key) or [])[:6]:
            if isinstance(item,str):
                name,_,note=item.partition(":")
                item={"name":name,"note":note}
            name=item.get("name") or item.get("team") or ""
            note=item.get("note") or ""
            delta=item.get("delta")
            _card(f,x,pos,w,rh-5)
            f.fit(name,x+13,pos+5 if c else pos+12,w-(116 if c else 135),20 if c else 27)
            if isinstance(delta,(int,float)):
                _right(f,f"{delta:+.1f}",x+w-13,pos+4 if c else pos+11,104,22 if c else 34,fill=color)
            pair=re.search(r"(-?\d+(?:\.\d+)?)\s*→\s*(-?\d+(?:\.\d+)?)",note)
            if pair:
                metric = ("Point margin" if item.get("kind") == "team" else "Game Score"
                          if item.get("kind") == "player" or "Game Score" in note else "Change")
                f.fit(f"{metric}: {pair[1]} → {pair[2]}",x+13,pos+29 if c else pos+58,w-26,16 if c else 25,bold=False,fill=B.MUTED)
            else:
                f.fit(note,x+13,pos+29 if c else pos+58,w-26,15 if c else 23,bold=False,fill=B.MUTED)
            if not c:
                f.fit(item.get("sample") or "",x+13,pos+99,w-26,19,bold=False,fill=B.MUTED)
            pos+=rh
        if not p.get(key):
            f.fit("No qualifying trends",x+13,pos+10,w-26,18 if c else 24,bold=False,fill=B.MUTED)
    if c:
        f.fit("Recent 3 logged games vs. prior 3",m,f.content_end-19,f.w-2*m,15,bold=False,fill=B.MUTED)


def _fraud(f,y,p):
    c,m=f.compact,f.margin
    items=(p.get("rows") or p.get("items") or [])[:6]
    if not items:
        _paragraph(f,p.get("reason") or "Waiting for more logged games.",m,y,f.w-2*m,f.content_end,20)
        return
    cols=2 if len(items)>3 else 1
    gap=12 if c else 18
    w=(f.w-2*m-(cols-1)*gap)//cols
    n=(len(items)+cols-1)//cols
    h=min(128 if c else 284,(f.content_end-y-(n-1)*gap-25)//n)
    for i,item in enumerate(items):
        x=m+(i%cols)*(w+gap)
        pos=y+(i//cols)*(h+gap)
        if isinstance(item,str):
            name,sep,note=item.partition(":")
            if not sep: name,note="Logged analysis",item
        else:
            name=item.get("name") or item.get("team") or "Logged analysis"
            note=item.get("note") or ""
        _card(f,x,pos,w,h)
        avg=re.search(r"averages ([\d.]+) points on (.*?) across (\d+) games",note)
        record=re.search(r"their teams are (\d+[–-]\d+)",note)
        ts=re.search(r"True shooting ([\d.]+) percent",note)
        f.fit(name.strip(),x+16,pos+8 if c else pos+19,w-32,24 if c else 38)
        if avg and record and ts:
            f.fit(f"{avg[2]} · {avg[3]} GP",x+16,pos+39 if c else pos+76,w-32,16 if c else 24,bold=False,fill=B.MUTED)
            cw=(w-32)//3
            for j,(v,label) in enumerate(((avg[1],"PPG"),(record[1],"W–L WHEN PLAYING"),(ts[1]+"%","TRUE SHOOTING"))):
                xx=x+16+j*cw
                f.fit(v,xx,pos+65 if c else pos+130,cw-8,27 if c else 56)
                f.fit(label,xx,pos+97 if c else pos+208,cw-8,13 if c else 19,bold=True,fill=B.MUTED,min_size=11)
        else:
            _paragraph(f,note,x+16,pos+(39 if c else 77),w-32,pos+h-6,16 if c else 25)
    f.fit("Editorial analysis · Not an official player rating",m,f.content_end-19 if c else f.content_end-30,f.w-2*m,15 if c else 22,bold=False,fill=B.MUTED)


def render_ladder(p,size="poster"):
    kind=p.get("kind")
    title=p.get("title") or {"power":"Power Rankings","mvp":"MVP Ladder","dpoy":"DPOY Ladder","stock":"Stock Up / Stock Down","fraud":"Fraud Watch","milestones":"Milestones","awards":"Official Awards · Highlights"}.get(kind,"Pact Network")
    kicker="Official results" if kind=="awards" else "Calculated analysis · Unofficial"
    f,y=_base(size,kicker,title,f"{p.get('season_label')} · {p.get('games_logged',0)} logged games",p)
    if kind=="stock":
        _stock(f,y,p)
        return f
    if kind=="fraud":
        _fraud(f,y,p)
        return f
    c,m=f.compact,f.margin
    rows=p.get("rows") or []
    if not rows:
        _paragraph(f,p.get("reason") or "Waiting on logged games.",m,y,f.w-2*m,f.content_end,20)
        return f
    max_rows=8 if c else 10
    shown=rows[:max_rows]
    w=f.w-2*m
    header=28 if c else 45
    award=kind=="awards"
    value_label={"power":"W–L","mvp":"LADDER SCORE","dpoy":"LADDER SCORE","awards":"AWARD"}.get(kind,"")
    f.text("PLAYER / TEAM" if not award else "RECIPIENT",m+(65 if not award else 15),y,15 if c else 22,bold=True,fill=B.MUTED)
    f.text(value_label,m+int(w*.63),y,15 if c else 22,bold=True,fill=B.MUTED)
    y+=header
    end=f.content_end-(24 if len(rows)>max_rows else 0)
    h=min(64 if c else 117,(end-y)//len(shown))
    for i,row in enumerate(shown):
        team=row.get("team") or ""
        name=row.get("name") or B.short_team(team)
        value=row.get("record") or row.get("value") or row.get("line") or ""
        _card(f,m,y,w,h-4,B.WHITE)
        if not award:
            if i==0:
                f.rounded((m+5,y+4,m+49,y+h-8),B.NAVY,7)
            f.fit(str(row.get("rank") or i+1),m+16,y+(h-(22 if c else 36))//2-4,32,21 if c else 32,fill=B.WHITE if i==0 else B.MUTED)
        x=m+(65 if not award else 15)
        yy=y+(h-(24 if c else 33))//2-3
        if team and row.get("name") and not award:
            if c:
                f.fit(name,x,yy,m+int(w*.44)-x,22)
                f.fit(B.short_team(team),m+int(w*.45),yy,m+int(w*.62)-(m+int(w*.45)),17,bold=False,fill=B.MUTED)
            else:
                f.fit(name,x,y+max(4,(h-63)//2),m+int(w*.61)-x,31)
                f.fit(B.short_team(team),x,y+max(4,(h-63)//2)+37,m+int(w*.61)-x,22,bold=False,fill=B.MUTED)
        else:
            f.fit(name,x,yy,m+int(w*.61)-x,22 if c else 31)
        f.fit(str(value),m+int(w*.63),yy,w*(.35 if award else .25),20 if c else 29,bold=not award)
        move=row.get("move")
        if isinstance(move,int) and move:
            _right(f,f"{move:+d}",f.w-m-15,yy,70,21 if c else 28,fill=B.GREEN if move>0 else B.RED)
        y+=h
    if len(rows)>max_rows:
        f.fit(f"Highlights · {len(shown)} of {len(rows)} entries",m,y+3,w,15 if c else 20,bold=False,fill=B.MUTED)
    return f


def render(payload: dict, size: str = "poster") -> Frame:
    frame=_render(payload,size)
    frame.trim()
    return frame


def _render(payload: dict, size: str) -> Frame:
    kind=payload.get("kind") or "game"
    if kind in ("game","series","championship"):
        return render_game(payload,size)
    if kind=="transaction":
        return render_transaction(payload,size)
    return render_ladder(payload,size)


def render_png(payload: dict, size: str = "poster") -> bytes:
    return render(payload,size).png_bytes()


def describe(payload: dict) -> str:
    return alt_text(payload)
