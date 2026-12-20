#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CAN-most z oknem (PC, dwa analizatory CAN).
Ramki z auta -> wyswietlacz i z powrotem; wybrane ramki mozna podmieniac / usuwac.

Instalacja (Windows):   pip install python-can pyserial
Uruchomienie:           python can_most_gui.py

Skladnia wzorca danych (bajty w hex, rozdzielone spacjami):
  ??        dowolny bajt (przy zamianie: zostaw oryginalny)
  42        dokladnie 0x42
  40/60     tylko bity z maski 60 (wartosc 40 pod maska 60), pozostale bity bez zmian
Przyklady:
  Warunek:  ?? ?? ?? ?? ?? ?? 22 ??         (ramka, ktorej bajt 6 = 0x22)
  Zamien na: ?? ?? ?? ?? ?? ?? 42 ??        (bajt 6 -> 0x42, reszta bez zmian)
  albo:     ?? ?? ?? ?? ?? ?? 40/60 ??      (ustaw bity 6:5 = 10b, reszta bitow bez zmian)
"""
import json, os, sys, threading, time, queue, copy
import can
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

PLIK_CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "can_most_config.json")

# ----------------------------------------------------------------- wzorce
def parsuj_wzorzec(tekst, dozwol_maske=True):
    """-> lista (wartosc, maska) lub None dla '??' ; pusty tekst -> []"""
    wyn = []
    for tok in tekst.replace(",", " ").split():
        if tok == "??" or tok == "?":
            wyn.append(None); continue
        if "/" in tok:
            if not dozwol_maske: raise ValueError(f"maska '{tok}' niedozwolona")
            w, m = tok.split("/", 1)
            w, m = int(w, 16), int(m, 16)
        else:
            w, m = int(tok, 16), 0xFF
        if not (0 <= w <= 255 and 0 <= m <= 255): raise ValueError(f"bajt poza zakresem: {tok}")
        wyn.append((w & m, m))
    if len(wyn) > 8: raise ValueError("maksymalnie 8 bajtow")
    return wyn

def pasuje(wz, dane):
    if len(dane) < len(wz): return False
    for i, t in enumerate(wz):
        if t is None: continue
        w, m = t
        if (dane[i] & m) != w: return False
    return True

def zastosuj(wz, dane):
    d = bytearray(dane)
    for i, t in enumerate(wz):
        if t is None or i >= len(d): continue
        w, m = t
        d[i] = (d[i] & ~m & 0xFF) | w
    # wzorzec dluzszy niz ramka: dopisz bajty (tylko pelne wartosci)
    for i in range(len(d), len(wz)):
        t = wz[i]
        d.append(0 if t is None else t[0])
    return bytes(d)

# ----------------------------------------------------------------- regula
def nowa_regula():
    return dict(wlaczona=True, opis="", id="390", rozszerzone=False, kierunek="auto>mfd",
                warunek="?? ?? ?? ?? ?? ?? 22 ??", akcja="zamien", nowe_id="",
                nowe_dane="?? ?? ?? ?? ?? ?? 42 ??")

def skompiluj(r):
    return dict(
        id=int(r["id"], 16), ext=bool(r["rozszerzone"]), kier=r["kierunek"],
        war=parsuj_wzorzec(r.get("warunek", "")), akcja=r["akcja"],
        nid=int(r["nowe_id"], 16) if r.get("nowe_id", "").strip() else None,
        nd=parsuj_wzorzec(r.get("nowe_dane", "")), on=r["wlaczona"])

# ----------------------------------------------------------------- silnik
class Silnik:
    def __init__(self):
        self.a = self.b = None
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.stat = {}      # (kier, id, ext) -> dict
        self.licz = dict(ab=0, ba=0, zm=0, usun=0, bl=0)
        self.reguly = {"auto>mfd": {}, "mfd>auto": {}}
        self.podmiana = True
        self.watki = []

    def ustaw_reguly(self, lista):
        nowe = {"auto>mfd": {}, "mfd>auto": {}}
        for r in lista:
            c = skompiluj(r)
            if not c["on"]: continue
            for k in (["auto>mfd", "mfd>auto"] if c["kier"] == "oba" else [c["kier"]]):
                nowe[k].setdefault((c["id"], c["ext"]), []).append(c)
        self.reguly = nowe

    def przetworz(self, kier, m):
        """-> (ramka_wyj lub None, zmieniona, usunieta)"""
        if m.is_remote_frame or m.is_error_frame: return m, False, False
        rl = self.reguly[kier].get((m.arbitration_id, bool(m.is_extended_id))) if self.podmiana else None
        if not rl: return m, False, False
        dane = bytes(m.data); id_ = m.arbitration_id; zm = False
        for c in rl:
            if not pasuje(c["war"], dane): continue
            if c["akcja"] == "usun": return None, False, True
            nd = zastosuj(c["nd"], dane) if c["nd"] else dane
            nid = c["nid"] if (c["akcja"] == "zamien_id" and c["nid"] is not None) else id_
            if nd != dane or nid != id_:
                zm = True; dane = nd; id_ = nid
        if not zm: return m, False, False
        return can.Message(arbitration_id=id_, is_extended_id=m.is_extended_id, data=dane), True, False

    def petla(self, kier, z, do):
        while not self.stop.is_set():
            try:
                m = z.recv(timeout=0.2)
            except Exception:
                with self.lock: self.licz["bl"] += 1
                time.sleep(0.01); continue
            if m is None or m.is_error_frame: continue
            wyj, zm, us = self.przetworz(kier, m)
            if wyj is not None:
                try: do.send(wyj, timeout=0.05)
                except Exception:
                    with self.lock: self.licz["bl"] += 1
            t = time.time()
            with self.lock:
                self.licz["ab" if kier == "auto>mfd" else "ba"] += 1
                if zm: self.licz["zm"] += 1
                if us: self.licz["usun"] += 1
                k = (kier, m.arbitration_id, bool(m.is_extended_id))
                s = self.stat.get(k)
                if s is None:
                    s = self.stat[k] = dict(n=0, t0=t, okres=0.0, we=b"", wy=b"", zm=False, us=False)
                if s["n"]: s["okres"] = (t - s["t0"]) if s["n"] == 1 else 0.8 * s["okres"] + 0.2 * (t - s["tl"])
                s["tl"] = t; s["n"] += 1
                s["we"] = bytes(m.data); s["wy"] = bytes(wyj.data) if wyj is not None else b""
                s["zm"] = zm; s["us"] = us

    def start(self, a, b):
        self.a, self.b = a, b
        self.stop.clear()
        self.watki = [threading.Thread(target=self.petla, args=("auto>mfd", a, b), daemon=True),
                      threading.Thread(target=self.petla, args=("mfd>auto", b, a), daemon=True)]
        for t in self.watki: t.start()

    def zatrzymaj(self):
        self.stop.set()
        for t in self.watki: t.join(timeout=1)
        for x in (self.a, self.b):
            try:
                if x: x.shutdown()
            except Exception: pass
        self.a = self.b = None

def otworz_magistrale(typ, kanal, predkosc, baud):
    kw = dict(interface=typ)
    if typ != "virtual": kw["bitrate"] = predkosc
    if typ == "slcan": kw.update(channel=kanal, ttyBaudrate=baud)
    elif typ == "gs_usb": kw.update(channel=0, index=int(kanal))
    else: kw.update(channel=kanal)
    return can.Bus(**kw)

# ----------------------------------------------------------------- GUI
KIER_ETYKIETY = {"auto>mfd": "auto → MFD", "mfd>auto": "MFD → auto", "oba": "oba kierunki"}
AKCJE = {"zamien": "zamień dane", "zamien_id": "zamień ID i dane", "usun": "usuń (nie przesyłaj)"}

class Okno(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("CAN-most – podmiana ramek")
        self.geometry("1120x720")
        self.silnik = Silnik()
        self.klucze = {}
        self.reguly = []
        self.cfg = dict(typ="slcan", auto="COM13", mfd="COM14", predkosc="500000", baud="2000000")
        self.wczytaj_cfg()
        self.zbuduj()
        try: self.silnik.ustaw_reguly(self.reguly)
        except Exception as e: messagebox.showerror("Błąd w zapisanych regułach", str(e))
        self.odswiez_reguly()
        self.after(300, self.odswiez)
        self.protocol("WM_DELETE_WINDOW", self.zamknij)

    # ---- ukladanie okna
    def zbuduj(self):
        g = ttk.LabelFrame(self, text="Połączenie"); g.pack(fill="x", padx=8, pady=6)
        self.v = {k: tk.StringVar(value=self.cfg[k]) for k in self.cfg}
        def poz(c, t, k, w=10, lista=None):
            ttk.Label(g, text=t).grid(row=0, column=c*2, padx=(8, 2), pady=6, sticky="e")
            if lista: e = ttk.Combobox(g, textvariable=self.v[k], values=lista, width=w)
            else: e = ttk.Entry(g, textvariable=self.v[k], width=w)
            e.grid(row=0, column=c*2+1, padx=2); return e
        poz(0, "Typ:", "typ", 10, ["slcan", "gs_usb", "pcan", "socketcan", "kvaser", "vector", "virtual"])
        poz(1, "Strona AUTA (kanał):", "auto", 10)
        poz(2, "Strona MFD (kanał):", "mfd", 10)
        poz(3, "Bitrate:", "predkosc", 8)
        poz(4, "Baud portu (slcan):", "baud", 9)
        self.przycisk = ttk.Button(g, text="▶ Start", command=self.przelacz); self.przycisk.grid(row=0, column=10, padx=10)
        self.chk_podmiana = tk.BooleanVar(value=True)
        ttk.Checkbutton(g, text="podmiana włączona", variable=self.chk_podmiana,
                        command=self.ustaw_podmiane).grid(row=0, column=11, padx=6)

        pw = ttk.PanedWindow(self, orient="vertical"); pw.pack(fill="both", expand=True, padx=8)
        # reguly
        fr = ttk.LabelFrame(pw, text="Reguły podmiany"); pw.add(fr, weight=1)
        kol = ("on", "id", "kier", "warunek", "akcja", "nowe")
        self.tr = ttk.Treeview(fr, columns=kol, show="headings", height=7, selectmode="browse")
        for k, t, w in (("on", "Wł.", 40), ("id", "ID", 70), ("kier", "Kierunek", 110), ("warunek", "Gdy dane pasują do", 260),
                        ("akcja", "Akcja", 140), ("nowe", "Nowe ID / nowe dane", 300)):
            self.tr.heading(k, text=t); self.tr.column(k, width=w, anchor="w")
        self.tr.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=4)
        self.tr.bind("<Double-1>", lambda e: self.edytuj())
        bt = ttk.Frame(fr); bt.pack(side="left", fill="y", padx=6, pady=4)
        for t, c in (("Dodaj", self.dodaj), ("Edytuj", self.edytuj), ("Włącz/wyłącz", self.przelacz_regule), ("Usuń", self.usun),
                     ("Zapisz do pliku…", self.zapisz_plik), ("Wczytaj z pliku…", self.wczytaj_plik)):
            ttk.Button(bt, text=t, command=c, width=17).pack(pady=2)
        # monitor
        fm = ttk.LabelFrame(pw, text="Ramki na żywo (dwuklik = utwórz regułę z tej ramki)"); pw.add(fm, weight=2)
        kol2 = ("kier", "id", "n", "okres", "we", "wy", "zm")
        self.tm = ttk.Treeview(fm, columns=kol2, show="headings", height=14)
        for k, t, w in (("kier", "Kierunek", 100), ("id", "ID", 70), ("n", "Liczba", 70), ("okres", "Okres [ms]", 80),
                        ("we", "Dane wejście", 250), ("wy", "Dane wyjście", 250), ("zm", "Status", 120)):
            self.tm.heading(k, text=t); self.tm.column(k, width=w, anchor="w")
        sb = ttk.Scrollbar(fm, command=self.tm.yview); self.tm.configure(yscrollcommand=sb.set)
        self.tm.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=4); sb.pack(side="left", fill="y", pady=4)
        self.tm.tag_configure("zm", background="#ffe9a8"); self.tm.tag_configure("us", background="#f6b8b8")
        self.tm.bind("<Double-1>", self.z_monitora)
        self.status = tk.StringVar(value="Zatrzymany.")
        ttk.Label(self, textvariable=self.status, relief="sunken", anchor="w").pack(fill="x", padx=8, pady=6)

    # ---- reguly
    def opis_nowe(self, r):
        if r["akcja"] == "usun": return "—"
        s = r["nowe_dane"]
        if r["akcja"] == "zamien_id" and r["nowe_id"].strip(): s = f"ID {r['nowe_id'].upper()}:  {s}"
        return s
    def odswiez_reguly(self):
        sel = self.tr.selection()
        self.tr.delete(*self.tr.get_children())
        for i, r in enumerate(self.reguly):
            self.tr.insert("", "end", iid=str(i), values=("✔" if r["wlaczona"] else "", r["id"].upper() + ("x" if r["rozszerzone"] else ""),
                           KIER_ETYKIETY[r["kierunek"]], r["warunek"] or "(dowolne)", AKCJE[r["akcja"]], self.opis_nowe(r)))
        if sel and sel[0] in self.tr.get_children(): self.tr.selection_set(sel[0])
    def zastosuj_reguly(self):
        try: self.silnik.ustaw_reguly(self.reguly)
        except Exception as e: messagebox.showerror("Błąd reguły", str(e)); return False
        self.zapisz_cfg(); self.odswiez_reguly(); return True
    def wybrana(self):
        s = self.tr.selection(); return int(s[0]) if s else None
    def dodaj(self, szablon=None):
        r = Dialog(self, szablon or nowa_regula(), "Nowa reguła").wynik
        if r: self.reguly.append(r); self.zastosuj_reguly()
    def edytuj(self):
        i = self.wybrana()
        if i is None: return
        r = Dialog(self, copy.deepcopy(self.reguly[i]), "Edycja reguły").wynik
        if r: self.reguly[i] = r; self.zastosuj_reguly()
    def usun(self):
        i = self.wybrana()
        if i is not None and messagebox.askyesno("Usuń", "Usunąć wybraną regułę?"):
            del self.reguly[i]; self.zastosuj_reguly()
    def przelacz_regule(self):
        i = self.wybrana()
        if i is not None: self.reguly[i]["wlaczona"] ^= True; self.zastosuj_reguly()
    def z_monitora(self, _=None):
        s = self.tm.selection()
        if not s: return
        kier, id_, ext = self.klucze.get(s[0], (None, None, None))
        if kier is None: return
        st = self.silnik.stat.get((kier, id_, ext))
        r = nowa_regula(); r["id"] = f"{id_:X}"; r["rozszerzone"] = ext; r["kierunek"] = kier
        if st:
            hexs = " ".join(f"{b:02X}" for b in st["we"])
            r["warunek"] = hexs; r["nowe_dane"] = hexs
        self.dodaj(r)
    def ustaw_podmiane(self): self.silnik.podmiana = self.chk_podmiana.get()

    # ---- start/stop
    def przelacz(self):
        if self.silnik.a is not None:
            self.silnik.zatrzymaj(); self.przycisk.config(text="▶ Start"); self.status.set("Zatrzymany."); return
        try:
            typ = self.v["typ"].get(); br = int(self.v["predkosc"].get()); bd = int(self.v["baud"].get())
            A = otworz_magistrale(typ, self.v["auto"].get(), br, bd)
            try: B = otworz_magistrale(typ, self.v["mfd"].get(), br, bd)
            except Exception: A.shutdown(); raise
        except Exception as e:
            messagebox.showerror("Nie można otworzyć adapterów", str(e)); return
        if not self.zastosuj_reguly(): A.shutdown(); B.shutdown(); return
        self.silnik.stat.clear(); self.silnik.licz = dict(ab=0, ba=0, zm=0, usun=0, bl=0)
        self.silnik.podmiana = self.chk_podmiana.get()
        self.silnik.start(A, B); self.przycisk.config(text="■ Stop"); self.zapisz_cfg()

    # ---- odswiezanie
    def odswiez(self):
        with self.silnik.lock:
            dane = {k: dict(v) for k, v in self.silnik.stat.items()}; l = dict(self.silnik.licz)
        self.klucze = {}
        sel = self.tm.selection(); sel_k = sel[0] if sel else None
        for k in sorted(dane, key=lambda x: (x[0], x[1])):
            s = dane[k]; iid = f"{'ab' if k[0] == 'auto>mfd' else 'ba'}_{k[1]:X}_{int(k[2])}"; self.klucze[iid] = k
            hexs = lambda b: " ".join(f"{x:02X}" for x in b)
            ok = f"{s['okres']*1000:.0f}" if s["n"] > 1 else ""
            status = "USUNIĘTA" if s["us"] else ("ZMIENIONA" if s["zm"] else "")
            tag = ("us",) if s["us"] else (("zm",) if s["zm"] else ())
            vals = (KIER_ETYKIETY[k[0]], f"{k[1]:X}" + ("x" if k[2] else ""), s["n"], ok, hexs(s["we"]), hexs(s["wy"]) if not s["us"] else "—", status)
            if self.tm.exists(iid): self.tm.item(iid, values=vals, tags=tag)
            else: self.tm.insert("", "end", iid=iid, values=vals, tags=tag)
        if self.silnik.a is not None:
            self.status.set(f"Działa.  auto→MFD: {l['ab']}   MFD→auto: {l['ba']}   zmienione: {l['zm']}   usunięte: {l['usun']}   błędy: {l['bl']}")
        self.after(300, self.odswiez)

    # ---- konfiguracja
    def zapisz_cfg(self):
        try:
            for k in self.cfg: self.cfg[k] = self.v[k].get()
            json.dump(dict(cfg=self.cfg, reguly=self.reguly), open(PLIK_CFG, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception: pass
    def wczytaj_cfg(self):
        try:
            d = json.load(open(PLIK_CFG, encoding="utf-8")); self.cfg.update(d.get("cfg", {})); self.reguly = d.get("reguly", [])
        except Exception:
            self.reguly = [nowa_regula()]
            self.reguly[0]["opis"] = "°F -> °C"
    def zapisz_plik(self):
        p = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("Reguły", "*.json")])
        if p: json.dump(self.reguly, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    def wczytaj_plik(self):
        p = filedialog.askopenfilename(filetypes=[("Reguły", "*.json")])
        if p:
            try: self.reguly = json.load(open(p, encoding="utf-8")); self.zastosuj_reguly()
            except Exception as e: messagebox.showerror("Błąd", str(e))
    def zamknij(self):
        if self.silnik.a is not None: self.silnik.zatrzymaj()
        self.zapisz_cfg(); self.destroy()

class Dialog(tk.Toplevel):
    def __init__(self, rodzic, r, tytul):
        super().__init__(rodzic); self.title(tytul); self.transient(rodzic); self.grab_set()
        self.r = r; self.wynik = None
        self.v = dict(wlaczona=tk.BooleanVar(value=r["wlaczona"]), opis=tk.StringVar(value=r.get("opis", "")), id=tk.StringVar(value=r["id"]),
                      rozszerzone=tk.BooleanVar(value=r["rozszerzone"]), kierunek=tk.StringVar(value=KIER_ETYKIETY[r["kierunek"]]),
                      warunek=tk.StringVar(value=r["warunek"]), akcja=tk.StringVar(value=AKCJE[r["akcja"]]),
                      nowe_id=tk.StringVar(value=r["nowe_id"]), nowe_dane=tk.StringVar(value=r["nowe_dane"]))
        f = ttk.Frame(self, padding=10); f.pack(fill="both", expand=True)
        def w(i, t, widget): ttk.Label(f, text=t).grid(row=i, column=0, sticky="e", padx=4, pady=4); widget.grid(row=i, column=1, sticky="we", padx=4)
        w(0, "Opis:", ttk.Entry(f, textvariable=self.v["opis"], width=46))
        w(1, "ID ramki (hex):", ttk.Entry(f, textvariable=self.v["id"], width=12))
        w(2, "", ttk.Checkbutton(f, text="ID rozszerzone (29-bit)", variable=self.v["rozszerzone"]))
        w(3, "Kierunek:", ttk.Combobox(f, textvariable=self.v["kierunek"], values=list(KIER_ETYKIETY.values()), state="readonly"))
        w(4, "Gdy dane pasują:", ttk.Entry(f, textvariable=self.v["warunek"], width=46))
        w(5, "Akcja:", ttk.Combobox(f, textvariable=self.v["akcja"], values=list(AKCJE.values()), state="readonly"))
        w(6, "Nowe ID (hex):", ttk.Entry(f, textvariable=self.v["nowe_id"], width=12))
        w(7, "Nowe dane:", ttk.Entry(f, textvariable=self.v["nowe_dane"], width=46))
        ttk.Label(f, justify="left", foreground="#555", text=(
            "Dane: bajty hex oddzielone spacją.  ??  = dowolny / bez zmian,   42  = dokładnie 0x42,\n"
            "40/60 = ustaw tylko bity z maski 60 na wartość 40 (reszta bitów bez zmian).\n"
            "Puste „Gdy dane pasują” = każda ramka o tym ID.  „Nowe ID” działa przy akcji „zamień ID i dane”.\n"
            "Przykład °F→°C:  warunek  ?? ?? ?? ?? ?? ?? 22 ??   nowe dane  ?? ?? ?? ?? ?? ?? 42 ??")).grid(row=8, column=0, columnspan=2, pady=6)
        w(9, "", ttk.Checkbutton(f, text="Reguła włączona", variable=self.v["wlaczona"]))
        b = ttk.Frame(f); b.grid(row=10, column=0, columnspan=2, pady=6)
        ttk.Button(b, text="OK", command=self.ok).pack(side="left", padx=6); ttk.Button(b, text="Anuluj", command=self.destroy).pack(side="left")
        self.wait_window(self)
    def ok(self):
        odw = {v: k for k, v in KIER_ETYKIETY.items()}; odwa = {v: k for k, v in AKCJE.items()}
        r = dict(wlaczona=self.v["wlaczona"].get(), opis=self.v["opis"].get(), id=self.v["id"].get().strip(),
                 rozszerzone=self.v["rozszerzone"].get(), kierunek=odw[self.v["kierunek"].get()], warunek=self.v["warunek"].get().strip(),
                 akcja=odwa[self.v["akcja"].get()], nowe_id=self.v["nowe_id"].get().strip(), nowe_dane=self.v["nowe_dane"].get().strip())
        try:
            skompiluj(r)
            if r["akcja"] == "zamien_id" and not r["nowe_id"]: raise ValueError("podaj nowe ID")
        except Exception as e:
            messagebox.showerror("Błędna reguła", str(e), parent=self); return
        self.wynik = r; self.destroy()

if __name__ == "__main__":
    Okno().mainloop()
