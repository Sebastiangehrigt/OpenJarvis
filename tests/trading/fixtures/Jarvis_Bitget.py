"""Python 3.10+ | python3 Jarvis_Bitget.py --test | python3 Jarvis_Bitget.py
Lokale Simulation. Keine Schlüssel. Ein Prozess je Arbeitsverzeichnis.
Strg+C beendet die Überwachung. Zustand in jarvis.json, Ereignisse auf stdout.
Kontoeinheit EUR bei konstantem Wechselkurs. Kein Funding oder Liquidationsmodell.

Auftrag für Claude Code zur Weiterentwicklung:
Arbeite in einem separaten Branch ohne Änderungen am laufenden JARVIS.
Implementiere einen separaten Bitget-Ausführungsadapter zuerst im offiziellen
Demo-Modus. Prüfe aktuelle Doku, regionale Verfügbarkeit und Kontomodus.
Behalte die untenstehenden Regeln für Scan und Risiko. Verwende nur ein
isoliertes Testkonto ohne andere Positionen, ohne Transfers, Auszahlungsrechte,
automatisches Nachschießen oder Zugriff auf die 30 EUR Reserve. Prüfe vor jedem
Einstieg echten EUR-Gegenwert, freien Saldo, Funding, Gebühren, Spread,
Kontraktgröße, Tick, Mindestorder und Rundung nach unten. Bei Abweichung aussetzen.
Maximal eine isolierte 2x-Position. Nutze börsenseitige angehängte SL/TP,
prüfe Schutz für jede Teilfüllung, bei fehlendem Schutz sofort reduce-only
schließen, alarmieren und sperren. Persistiere Client-Order-ID vor Versand,
nach Timeout niemals blind wiederholen. Gleiche Positionen, Orders und Fills
nach Neustart und laufend ab. Bei Unklarheit keine neuen Risiken. Implementiere
persistente Notabschaltung, Prozesssperre, Heartbeat und einen lokalen
Dienst mit automatischem Neustart. Teste API-Ausfall, Slippage, Doppelsignale,
Teilfüllungen, Neustart und verwaiste Orders. Backtest ohne Zukunftsdaten
mit separatem Prüfzeitraum und realistischen Kosten. Berichte Nettoergebnis,
Drawdown und Tradezahl. Keine echten Orders, Deployments, Telegram-Nachrichten
oder Kosten ohne gesonderte Freigabe. Keine Schlüssel im Code oder Chat.
"""
import json, math, sys, time
from pathlib import Path
from urllib.request import urlopen

FILE = Path("jarvis.json")
STEP = 300000
PAIRS = ("BTCUSDT","ETHUSDT","SOLUSDT")
COST = .001  # angenommene Gebühren und Slippage je Seite
def initial():
    return dict(wallet=20., pos=None, last=0, halted=False)

def candles(symbol):
    url = ("https://api.bitget.com/api/v3/market/candles?category=USDT-FUTURES"
           f"&interval=5m&limit=100&symbol={symbol}")
    with urlopen(url, timeout=7) as r:
        data=json.load(r)
    if data["code"]!="00000":
        raise ValueError(data["code"])
    now=int(time.time()*1000)
    rows=sorted((int(x[0]),*map(float,x[1:5])) for x in data["data"]
                if int(x[0])+STEP<=now)
    if len(rows)<22 or now-rows[-1][0]>=2*STEP:
        raise ValueError("Veraltete Daten")
    for i,(t,o,h,l,c) in enumerate(rows):
        if (i and t-rows[i-1][0]!=STEP) or not (
            0<l<=min(o,c)<=max(o,c)<=h<math.inf and math.isfinite(c)):
            raise ValueError("Fehlerhafte Kerzen")
    return rows

def signal(rows):
    prev=rows[-21:-1]
    close=rows[-1][4]
    return (close>max(x[2] for x in prev))-(close<min(x[3] for x in prev))

def enter(s,symbol,d,bar):
    n=min(2*s["wallet"]*.5,.25/(.01+2*COST))
    if s["halted"] or s["pos"] or n<5 or s["wallet"]<=1 or not d:
        return
    s["pos"]=[symbol,d,bar[4],n,bar[0]]
    s["wallet"]-=n*COST

def monitor(s,rows):
    symbol,d,p,n,start=s["pos"]
    if rows[0][0]>s["last"]+STEP:
        raise ValueError("Datenlücke bei offener Position – Verlauf prüfen")
    stop,target=p*(1-d*.01),p*(1+d*.02)
    for t,o,h,l,c in rows:
        if t<=s["last"]:
            continue
        s["last"]=t
        if d*((l if d==1 else h)-stop)<=0:
            fill=min(o,stop) if d==1 else max(o,stop)
        elif d*((h if d==1 else l)-target)>=0:
            fill=target
        elif t-start>=12*STEP:
            fill=c
        else:
            continue
        gross=n*d*(fill/p-1)
        s["wallet"]+=gross-n*COST*fill/p
        s["pos"]=None
        s["halted"]=s["wallet"]<=2.5
        print("EXIT",symbol,fill,"Saldo",s["wallet"],flush=True)
        return

def cycle(s):
    if s["pos"]:
        monitor(s,candles(s["pos"][0]))
        return
    markets={k:candles(k) for k in PAIRS}
    times={r[-1][0] for r in markets.values()}
    if len(times)!=1 or min(times)<=s["last"]:
        return
    s["last"]=min(times)
    choices=[(abs(r[-1][4]/r[-2][4]-1),k,signal(r))
             for k,r in markets.items() if signal(r)]
    if choices:
        _,k,d=max(choices)
        enter(s,k,d,markets[k][-1])

def test():
    bar=(STEP,100,100,100,100)
    for d in (1,-1):
        assert signal([bar]*20+[(STEP,100,102,98,100+d)])==d
        for win in (True,False):
            s=initial()
            s["last"]=STEP
            enter(s,"BTCUSDT",d,bar)
            end=100+3*d if win else 100-2*d
            monitor(s,[(2*STEP,100,max(end,100),min(end,100),end)])
            assert s["pos"] is None and (s["wallet"]>20)==win
    s=initial()
    s.update(wallet=2.51,last=STEP,pos=["BTCUSDT",1,100,6,STEP])
    monitor(s,[(2*STEP,95,103,94,100)])
    assert s["halted"] and s["wallet"]<2.22
    enter(s,"BTCUSDT",1,bar)
    assert not s["pos"]
    print("OK")

if __name__=="__main__":
    if sys.argv[1:]==["--test"]:
        test()
        sys.exit()
    if len(sys.argv)>1:
        sys.exit("Nur Simulation oder --test")
    s=json.loads(FILE.read_text()) if FILE.exists() else initial()
    while not s["halted"]:
        try:
            cycle(s)
        except (OSError,ValueError,KeyError,IndexError,TypeError) as err:
            print("Datenfehler",err,flush=True)
            time.sleep(30)
            continue
        tmp=FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(s,allow_nan=False))
        tmp.replace(FILE)
        print(time.strftime("%F %T"),s,flush=True)
        if not s["halted"]:
            time.sleep(30)
