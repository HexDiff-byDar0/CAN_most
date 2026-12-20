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
import json, os, sys, threading, time, queue, copy, csv
from collections import deque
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

# Kandydaci do testu: (ID, bajt, maska stalych bitow w logu, ich wartosc w logu) - tylko bajty czytane przez firmware
KANDYDACI = [
    (0x139, 1, 0xF0, 0x30),
    (0x139, 4, 0xFF, 0x08),
    (0x228, 2, 0xFF, 0x40),
    (0x241, 4, 0xFF, 0x00),
    (0x245, 4, 0xFF, 0x4C),
    (0x321, 1, 0xF0, 0x30),
    (0x321, 4, 0xFF, 0x00),
    (0x321, 5, 0xFF, 0x00),
    (0x321, 6, 0xFF, 0x04),
    (0x321, 7, 0xFF, 0x0F),
    (0x322, 2, 0xFF, 0x06),
    (0x322, 3, 0xFF, 0x05),
    (0x322, 5, 0xFF, 0x10),
    (0x322, 6, 0xFF, 0x00),
    (0x325, 1, 0xF0, 0x70),
    (0x325, 2, 0xFF, 0xC1),
    (0x325, 3, 0xFF, 0x00),
    (0x325, 4, 0xFF, 0x00),
    (0x328, 4, 0xFF, 0x00),
    (0x32B, 4, 0xDF, 0x00),
    (0x32B, 5, 0xFF, 0x00),
    (0x345, 2, 0xFF, 0x41),
    (0x345, 3, 0xFF, 0x3D),
    (0x345, 4, 0xFF, 0x3E),
    (0x390, 2, 0xFF, 0x11),
    (0x390, 3, 0xFF, 0x0E),
    (0x390, 4, 0xFF, 0x61),
    (0x390, 5, 0xFF, 0xFA),
    (0x390, 6, 0xFF, 0x03),
    (0x393, 3, 0xFF, 0x90),
    (0x39A, 1, 0xF0, 0x90),
    (0x39A, 6, 0xF0, 0x00),
    (0x39A, 7, 0xFF, 0x41),
    (0x3AC, 2, 0xFF, 0x0F),
    (0x3AC, 4, 0xFF, 0x40),
    (0x3AC, 6, 0xFF, 0x00),
    (0x3AC, 7, 0xFF, 0x03),
    (0x3B6, 1, 0xFF, 0x00),
    (0x3B6, 2, 0xFF, 0x07),
    (0x3B6, 4, 0xFF, 0x00),
    (0x3BC, 2, 0xFF, 0x00),
    (0x3BC, 6, 0xFF, 0x00),
    (0x3E5, 3, 0xFF, 0x00),
    (0x3E5, 4, 0xFF, 0x00),
    (0x3E5, 5, 0xFF, 0x00),
    (0x3E5, 6, 0xFF, 0x00),
    (0x3E5, 7, 0xFF, 0x00),
    (0x40B, 7, 0xFF, 0x00),
    (0x422, 1, 0xFF, 0x00),
    (0x422, 4, 0xFF, 0xFF),
    (0x432, 1, 0xFF, 0xE4),
    (0x651, 3, 0xFF, 0x02),
    (0x651, 4, 0xFF, 0x40),
    (0x651, 6, 0xFF, 0xA0),
    (0x672, 2, 0xDE, 0x04),
    (0x672, 3, 0xFF, 0x98),
    (0x672, 4, 0xFF, 0x20),
    (0x672, 5, 0xFF, 0xFC),
    (0x672, 6, 0xFF, 0x52),
    (0x68C, 1, 0xF0, 0x10),
    (0x68C, 2, 0x12, 0x12),
    (0x68C, 3, 0xFF, 0x00),
    (0x68C, 7, 0xFF, 0x00),
    (0x68D, 7, 0xFD, 0x00),
    (0x6B1, 2, 0xFF, 0x6A),
    (0x6B1, 3, 0xFF, 0x1E),
    (0x6B1, 4, 0xFF, 0x24),
    (0x6B1, 5, 0xFF, 0x08),
    (0x6B1, 6, 0xFF, 0x94),
    (0x6B1, 7, 0xFF, 0x35)
]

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

def regula_z_edycji(orig, nowe, tryb, usun, id_, ext, kier):
    """orig: bajty ramki; nowe: lista (int|None) po edycji. -> regula (dict) lub None gdy brak zmian."""
    zm = [i for i, x in enumerate(nowe) if x is not None and (i >= len(orig) or x != orig[i])]
    r = nowa_regula(); r["id"] = f"{id_:X}"; r["rozszerzone"] = ext; r["kierunek"] = kier
    n = max(len(orig), max(zm) + 1) if zm else len(orig)
    if tryb == "wejscie" and zm:
        warunek = " ".join(f"{orig[i]:02X}" if (i in zm and i < len(orig)) else "??" for i in range(n))
    else:
        warunek = ""
    if usun:
        r.update(akcja="usun", warunek=warunek, nowe_dane="", opis="usuń ramkę"); return r
    if not zm: return None
    r.update(warunek=warunek, nowe_dane=" ".join(f"{nowe[i]:02X}" if i in zm else "??" for i in range(n)), opis="z edytora ramki")
    return r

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
        self.ostatni_blad = ""
        self.test = None
        self.rx = dict(a=0, b=0); self.tx = dict(a=0, b=0)
        self.kolejka = deque(maxlen=5000)     # dla podgladu w oknie
        self.zapis = deque(maxlen=300000)     # pelny zapis do pliku
        self.t_start = time.time()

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
        t = self.test
        if t is not None and kier == "auto>mfd" and m.arbitration_id == t[0] and not m.is_extended_id and len(m.data) > t[1]:
            dd = bytearray(m.data); dd[t[1]] ^= t[2]
            m = can.Message(arbitration_id=m.arbitration_id, is_extended_id=False, data=bytes(dd))
            wyn = self.przetworz_reguly(kier, m)
            return wyn[0], True, wyn[2]
        return self.przetworz_reguly(kier, m)

    def przetworz_reguly(self, kier, m):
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
            except Exception as e:
                with self.lock: self.licz["bl"] += 1; self.ostatni_blad = f"odbiór ({kier.split('>')[0]}): {e}"
                time.sleep(0.01); continue
            if m is None or m.is_error_frame: continue
            self.rx["a" if kier == "auto>mfd" else "b"] += 1
            wyj, zm, us = self.przetworz(kier, m)
            if wyj is not None:
                try:
                    do.send(wyj, timeout=0.05); self.tx["b" if kier == "auto>mfd" else "a"] += 1
                except Exception as e:
                    with self.lock: self.licz["bl"] += 1; self.ostatni_blad = f"wysyłka ({'MFD' if kier == 'auto>mfd' else 'auto'}): {e}"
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
            wpis = (t - self.t_start, kier, m.arbitration_id, bool(m.is_extended_id), bytes(m.data),
                    bytes(wyj.data) if wyj is not None else b"", zm, us, wyj.arbitration_id if wyj is not None else None)
            self.kolejka.append(wpis); self.zapis.append(wpis)

    def wstrzyknij(self, strona, id_, ext, dane):
        """strona: 'mfd' (wysylka do wyswietlacza) lub 'auto' (wysylka do auta)"""
        bus = self.b if strona == "mfd" else self.a
        if bus is None: raise RuntimeError("most nie jest uruchomiony")
        bus.send(can.Message(arbitration_id=id_, is_extended_id=ext, data=dane), timeout=0.2)
        wpis = (time.time() - self.t_start, "auto>mfd" if strona == "mfd" else "mfd>auto", id_, ext, bytes(dane), bytes(dane), False, False, None)
        wpis = wpis[:6] + (False, False, "WSTRZYKNIĘTA")
        self.kolejka.append(wpis); self.zapis.append(wpis)

    def start(self, a, b):
        self.a, self.b = a, b
        self.stop.clear(); self.t_start = time.time()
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

TYPY = ["slcan", "gs_usb", "pcan", "socketcan", "kvaser", "vector", "usb2can", "canalystii", "seeedstudio", "virtual"]

def otworz_magistrale(typ, kanal, predkosc, baud, opcje=""):
    """typ: interfejs python-can. slcan = CANable z firmware slcan (port COM);
    gs_usb = CANable z firmware candlelight / adaptery gs_usb (kanal = numer 0,1,... urzadzenia)."""
    kanal = str(kanal).strip()
    kw = dict(interface=typ)
    if typ != "virtual": kw["bitrate"] = predkosc
    if typ == "slcan": kw.update(channel=kanal, ttyBaudrate=baud)
    elif typ == "gs_usb":
        kw.update(channel=int(kanal or 0), index=int(kanal or 0))
    elif typ in ("pcan", "kvaser", "vector", "canalystii", "usb2can"):
        kw.update(channel=int(kanal) if kanal.isdigit() else kanal)
    else: kw.update(channel=kanal)
    if opcje.strip():
        kw.update(json.loads(opcje))          # dodatkowe parametry, np. {"fd": false}
    return can.Bus(**kw)

def wykryj_adaptery():
    """Tekstowy raport: porty COM, urzadzenia USB (VID:PID), konfiguracje wykryte przez python-can."""
    out = []
    try:
        from serial.tools import list_ports
        p = list(list_ports.comports())
        out.append("== Porty szeregowe (CANable z firmware slcan pojawia sie tutaj) ==")
        for x in p:
            vp = f"{x.vid:04X}:{x.pid:04X}" if x.vid else "----:----"
            out.append(f"  {x.device:8s} {vp}  {x.description}")
        if not p: out.append("  (brak)")
    except Exception as e:
        out.append(f"== Porty szeregowe: błąd: {e}")
    out.append("")
    try:
        import usb.core, usb.util
        out.append("== Urządzenia USB (VID:PID) ==")
        n = 0
        for d in usb.core.find(find_all=True):
            try: pr = usb.util.get_string(d, d.iProduct) if d.iProduct else ""
            except Exception: pr = ""
            ZN = {(0x1D50, 0x606F): "  <- candlelight / gs_usb", (0xAD50, 0x60C4): "  <- CANable (slcan)"}
            out.append(f"  {d.idVendor:04X}:{d.idProduct:04X}  {pr}{ZN.get((d.idVendor, d.idProduct), '')}"); n += 1
        if not n: out.append("  (nic nie widać – brak sterownika libusb?)")
    except Exception as e:
        out.append(f"== USB: niedostępne ({e.__class__.__name__}: {e})")
    out.append("")
    out.append("== Wykryte przez python-can ==")
    for iface in ("gs_usb", "slcan", "pcan", "usb2can", "canalystii", "seeedstudio", "kvaser", "vector"):
        try:
            c = can.detect_available_configs(iface)
            for x in c: out.append(f"  {iface}: {x}")
        except Exception as e:
            out.append(f"  {iface}: (błąd: {e.__class__.__name__})")
    return "\n".join(out)

# ----------------------------------------------------------------- GUI
KIER_ETYKIETY = {"auto>mfd": "auto → MFD", "mfd>auto": "MFD → auto", "oba": "oba kierunki"}
AKCJE = {"zamien": "zamień dane", "zamien_id": "zamień ID i dane", "usun": "usuń (nie przesyłaj)"}

class Okno(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("CAN-most – podmiana ramek")
        self.geometry("1180x820")
        self.silnik = Silnik()
        self.klucze = {}
        self.reguly = []
        self.cfg = dict(typ_a="gs_usb", auto="0", opcje_a="", typ_b="slcan", mfd="COM3", opcje_b="", predkosc="500000", baud="2000000")
        self.wczytaj_cfg()
        self.zbuduj()
        try: self.silnik.ustaw_reguly(self.reguly)
        except Exception as e: messagebox.showerror("Błąd w zapisanych regułach", str(e))
        self.odswiez_reguly()
        self.after(300, self.odswiez)
        self.protocol("WM_DELETE_WINDOW", self.zamknij)

    # ---- ukladanie okna
    def zbuduj(self):
        g = ttk.LabelFrame(self, text="Połączenie (każda strona może mieć inny adapter)"); g.pack(fill="x", padx=8, pady=6)
        self.v = {k: tk.StringVar(value=self.cfg[k]) for k in self.cfg}
        def wiersz(r, tytul, kt, kk, ko, podp):
            ttk.Label(g, text=tytul, font=("TkDefaultFont", 9, "bold")).grid(row=r, column=0, padx=(8, 4), pady=4, sticky="e")
            ttk.Label(g, text="typ:").grid(row=r, column=1, sticky="e")
            ttk.Combobox(g, textvariable=self.v[kt], values=TYPY, width=11).grid(row=r, column=2, padx=2)
            ttk.Label(g, text="kanał / port:").grid(row=r, column=3, sticky="e", padx=(8, 2))
            ttk.Entry(g, textvariable=self.v[kk], width=10).grid(row=r, column=4, padx=2)
            ttk.Label(g, text="opcje JSON:").grid(row=r, column=5, sticky="e", padx=(8, 2))
            ttk.Entry(g, textvariable=self.v[ko], width=22).grid(row=r, column=6, padx=2)
            ttk.Label(g, text=podp, foreground="#666").grid(row=r, column=7, sticky="w", padx=8)
        wiersz(0, "Strona AUTA", "typ_a", "auto", "opcje_a", "slcan: COM5   gs_usb: 0, 1…")
        wiersz(1, "Strona MFD", "typ_b", "mfd", "opcje_b", "slcan: COM5   gs_usb: 0, 1…")
        d = ttk.Frame(g); d.grid(row=2, column=0, columnspan=8, sticky="we", padx=8, pady=4)
        ttk.Label(d, text="Bitrate:").pack(side="left"); ttk.Entry(d, textvariable=self.v["predkosc"], width=8).pack(side="left", padx=(2, 12))
        ttk.Label(d, text="Baud portu (tylko slcan):").pack(side="left"); ttk.Entry(d, textvariable=self.v["baud"], width=9).pack(side="left", padx=(2, 12))
        ttk.Button(d, text="🔍 Wykryj adaptery", command=self.wykryj).pack(side="left", padx=6)
        self.przycisk = ttk.Button(d, text="▶ Start", command=self.przelacz); self.przycisk.pack(side="left", padx=14)
        ttk.Button(d, text="🧪 Test bitów (szukanie °C/°F)", command=lambda: TestBitow(self)).pack(side="left", padx=6)
        self.chk_podmiana = tk.BooleanVar(value=True)
        ttk.Checkbutton(d, text="podmiana włączona", variable=self.chk_podmiana, command=self.ustaw_podmiane).pack(side="left", padx=6)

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
        # podglad: dwie zakladki
        fm = ttk.LabelFrame(pw, text="Podgląd ramek (dwuklik na ramce = edytor bajtów i utworzenie reguły)"); pw.add(fm, weight=3)
        pasek = ttk.Frame(fm); pasek.pack(fill="x", padx=4, pady=(4, 0))
        self.pauza = tk.BooleanVar(value=False); self.autoprz = tk.BooleanVar(value=True)
        self.tylko_zm = tk.BooleanVar(value=False)
        self.filtr = tk.StringVar(value="")
        ttk.Checkbutton(pasek, text="⏸ Pauza", variable=self.pauza).pack(side="left", padx=4)
        ttk.Checkbutton(pasek, text="autoprzewijanie", variable=self.autoprz).pack(side="left", padx=4)
        ttk.Checkbutton(pasek, text="tylko zmienione/usunięte", variable=self.tylko_zm).pack(side="left", padx=4)
        ttk.Label(pasek, text="Filtr ID (hex, spacje; puste = wszystkie):").pack(side="left", padx=(12, 2))
        ttk.Entry(pasek, textvariable=self.filtr, width=22).pack(side="left")
        ttk.Button(pasek, text="Wyczyść", command=self.wyczysc).pack(side="left", padx=8)
        ttk.Button(pasek, text="Zapisz log (CSV)…", command=self.zapisz_log).pack(side="left", padx=2)
        ttk.Button(pasek, text="Wyślij ramkę…", command=self.wyslij_okno).pack(side="right", padx=4)
        ttk.Button(pasek, text="Edytuj zaznaczoną…", command=self.z_monitora).pack(side="right", padx=4)
        self.nb = ttk.Notebook(fm); self.nb.pack(fill="both", expand=True, padx=4, pady=4)
        # zakladka 1: strumien wszystkich ramek
        f1 = ttk.Frame(self.nb); self.nb.add(f1, text="Strumień – wszystkie ramki")
        self.ts = ttk.Treeview(f1, columns=("t", "kier", "id", "dlc", "we", "wy", "st"), show="headings", height=12)
        for k, t, w in (("t", "Czas [s]", 80), ("kier", "Kierunek", 100), ("id", "ID", 80), ("dlc", "DLC", 40),
                        ("we", "Dane wejście", 230), ("wy", "Dane wyjście", 230), ("st", "Status", 130)):
            self.ts.heading(k, text=t); self.ts.column(k, width=w, anchor="w")
        sb1 = ttk.Scrollbar(f1, command=self.ts.yview); self.ts.configure(yscrollcommand=sb1.set)
        self.ts.pack(side="left", fill="both", expand=True); sb1.pack(side="left", fill="y")
        self.ts.tag_configure("zm", background="#ffe9a8"); self.ts.tag_configure("us", background="#f6b8b8")
        self.ts.tag_configure("wst", background="#cfe8ff")
        self.ts.bind("<Double-1>", lambda e: self.z_monitora("ts"))
        self.wpisy_ts = {}
        # zakladka 2: ostatnia ramka kazdego ID
        f2 = ttk.Frame(self.nb); self.nb.add(f2, text="Wg ID – ostatnia ramka")
        kol2 = ("kier", "id", "n", "okres", "we", "wy", "zm")
        self.tm = ttk.Treeview(f2, columns=kol2, show="headings", height=12)
        for k, t, w in (("kier", "Kierunek", 100), ("id", "ID", 70), ("n", "Liczba", 70), ("okres", "Okres [ms]", 80),
                        ("we", "Dane wejście", 250), ("wy", "Dane wyjście", 250), ("zm", "Status", 120)):
            self.tm.heading(k, text=t); self.tm.column(k, width=w, anchor="w")
        sb = ttk.Scrollbar(f2, command=self.tm.yview); self.tm.configure(yscrollcommand=sb.set)
        self.tm.pack(side="left", fill="both", expand=True); sb.pack(side="left", fill="y")
        self.tm.tag_configure("zm", background="#ffe9a8"); self.tm.tag_configure("us", background="#f6b8b8")
        self.tm.bind("<Double-1>", lambda e: self.z_monitora("tm"))
        self.cykle = {}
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
    def z_monitora(self, zrodlo=None):
        zr = zrodlo if zrodlo in ("ts", "tm") else ("ts" if self.nb.index(self.nb.select()) == 0 else "tm")
        if zr == "ts":
            sel = self.ts.selection()
            if not sel or sel[0] not in self.wpisy_ts: return
            _, kier, id_, ext, we, wy, *_ = self.wpisy_ts[sel[0]]
        else:
            sel = self.tm.selection()
            if not sel: return
            kier, id_, ext = self.klucze.get(sel[0], (None, None, None))
            if kier is None: return
            st = self.silnik.stat.get((kier, id_, ext)); we = st["we"] if st else b""
        EdytorRamki(self, kier, id_, ext, we)

    def dodaj_z_edytora(self, r):
        self.reguly.append(r); self.zastosuj_reguly()

    def wyczysc(self):
        self.ts.delete(*self.ts.get_children()); self.wpisy_ts.clear()
        self.silnik.kolejka.clear(); self.silnik.zapis.clear()

    def zapisz_log(self):
        p = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not p: return
        hexs = lambda b: " ".join(f"{x:02X}" for x in b)
        with open(p, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["czas_s", "kierunek", "id_hex", "rozszerzone", "dane_wejscie", "dane_wyjscie", "status"])
            for (t, k, i, e, we, wy, zm, us, x) in list(self.silnik.zapis):
                st = x if isinstance(x, str) else ("usunieta" if us else ("zmieniona" if zm else ""))
                w.writerow([f"{t:.4f}", k, f"{i:X}", int(e), hexs(we), hexs(wy), st])
        messagebox.showinfo("Zapisano", f"Zapisano {len(self.silnik.zapis)} ramek.")

    def wyslij_okno(self):
        WyslijRamke(self)

    def wykryj(self):
        w = tk.Toplevel(self); w.title("Wykryte adaptery"); w.geometry("760x460")
        t = tk.Text(w, font=("Consolas", 10), wrap="none"); t.pack(fill="both", expand=True)
        t.insert("end", "Szukam…"); w.update_idletasks()
        def pokaz():
            txt = wykryj_adaptery(); t.delete("1.0", "end"); t.insert("end", txt)
        w.after(50, pokaz)

    def ustaw_podmiane(self): self.silnik.podmiana = self.chk_podmiana.get()

    # ---- start/stop
    def przelacz(self):
        if self.silnik.a is not None:
            self.silnik.zatrzymaj(); self.przycisk.config(text="▶ Start"); self.status.set("Zatrzymany."); return
        try:
            br = int(self.v["predkosc"].get()); bd = int(self.v["baud"].get())
            if (self.v["typ_a"].get(), self.v["auto"].get().strip()) == (self.v["typ_b"].get(), self.v["mfd"].get().strip()) and self.v["typ_a"].get() != "virtual":
                raise ValueError("Strona auta i strona MFD wskazują ten sam adapter/kanał.")
            try: A = otworz_magistrale(self.v["typ_a"].get(), self.v["auto"].get(), br, bd, self.v["opcje_a"].get())
            except Exception as e: raise RuntimeError(f"Strona AUTA ({self.v['typ_a'].get()} {self.v['auto'].get()}): {e}")
            try: B = otworz_magistrale(self.v["typ_b"].get(), self.v["mfd"].get(), br, bd, self.v["opcje_b"].get())
            except Exception as e:
                A.shutdown(); raise RuntimeError(f"Strona MFD ({self.v['typ_b'].get()} {self.v['mfd'].get()}): {e}")
        except Exception as e:
            messagebox.showerror("Nie można otworzyć adapterów", str(e)); return
        if not self.zastosuj_reguly(): A.shutdown(); B.shutdown(); return
        self.silnik.stat.clear(); self.silnik.licz = dict(ab=0, ba=0, zm=0, usun=0, bl=0)
        self.silnik.rx = dict(a=0, b=0); self.silnik.tx = dict(a=0, b=0); self.silnik.ostatni_blad = ""
        self.silnik.podmiana = self.chk_podmiana.get()
        self.silnik.start(A, B); self.przycisk.config(text="■ Stop"); self.zapisz_cfg()

    # ---- odswiezanie
    def pokaz_strumien(self):
        if self.pauza.get(): return
        hexs = lambda b: " ".join(f"{x:02X}" for x in b)
        try:
            flt = {int(x, 16) for x in self.filtr.get().replace(",", " ").split()}
        except ValueError:
            flt = set()
        tylko = self.tylko_zm.get(); n = 0; ostatni = None
        while self.silnik.kolejka and n < 400:
            try: w = self.silnik.kolejka.popleft()
            except IndexError: break
            t, kier, id_, ext, we, wy, zm, us, x = w
            if flt and id_ not in flt: continue
            wst = isinstance(x, str)
            if tylko and not (zm or us or wst): continue
            st = x if wst else ("USUNIĘTA" if us else ("ZMIENIONA" if zm else ""))
            tag = ("wst",) if wst else (("us",) if us else (("zm",) if zm else ()))
            iid = self.ts.insert("", "end", values=(f"{t:.3f}", KIER_ETYKIETY[kier], f"{id_:X}" + ("x" if ext else ""), len(we),
                                 hexs(we), "—" if us else hexs(wy), st), tags=tag)
            self.wpisy_ts[iid] = w; ostatni = iid; n += 1
        dzieci = self.ts.get_children()
        if len(dzieci) > 2000:
            for iid in dzieci[:len(dzieci) - 2000]:
                self.ts.delete(iid); self.wpisy_ts.pop(iid, None)
        if ostatni and self.autoprz.get(): self.ts.see(ostatni)

    def odswiez(self):
        with self.silnik.lock:
            dane = {k: dict(v) for k, v in self.silnik.stat.items()}; l = dict(self.silnik.licz)
        self.pokaz_strumien()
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
            sl = self.silnik
            self.status.set(f"Działa.  odebrane z auta: {sl.rx['a']}  wysłane do MFD: {sl.tx['b']}   |   odebrane z MFD: {sl.rx['b']}  wysłane do auta: {sl.tx['a']}   |   zmienione: {l['zm']}  usunięte: {l['usun']}  błędy: {l['bl']}"
                            + (f"   |   ostatni błąd: {sl.ostatni_blad}" if sl.ostatni_blad else ""))
        self.after(300, self.odswiez)

    # ---- konfiguracja
    def zapisz_cfg(self):
        try:
            for k in self.cfg: self.cfg[k] = self.v[k].get()
            json.dump(dict(cfg=self.cfg, reguly=self.reguly), open(PLIK_CFG, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception: pass
    def wczytaj_cfg(self):
        try:
            d = json.load(open(PLIK_CFG, encoding="utf-8")); c = d.get("cfg", {})
            if "typ" in c: c.setdefault("typ_a", c["typ"]); c.setdefault("typ_b", c["typ"])
            self.cfg.update({k: v for k, v in c.items() if k in self.cfg}); self.reguly = d.get("reguly", [])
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

class TestBitow(tk.Toplevel):
    """Automatyczne odwracanie stalych bitow w ramkach (strona auto->MFD), krok po kroku.
    Ty patrzysz na MFD i klikasz 'ZMIENIŁO SIĘ', gdy temperatura/jednostka zmieni wygląd."""
    def __init__(self, rodzic):
        super().__init__(rodzic); self.title("Test bitów – szukanie jednostki"); self.geometry("640x520")
        self.rodzic = rodzic; self.silnik = rodzic.silnik
        self.lista = [dict(id=i, bajt=b, xor=m, opis="cały bajt") for (i, b, m, w) in KANDYDACI]
        self.i = -1; self.zadanie = None; self.trafienia = []; self.tryb = "bajty"; self.zapas = None
        f = ttk.Frame(self, padding=8); f.pack(fill="both", expand=True)
        ttk.Label(f, justify="left", wraplength=600, text=(
            "Most musi być uruchomiony (Start). W menu MFD wejdź na ekran z temperaturą (woda/olej/zewnętrzna).\n"
            "Program co kilka sekund odwraca stałe bity w jednej ramce i wysyła ją do MFD. Gdy zobaczysz zmianę "
            "(inna jednostka, inne liczby, inny ekran), kliknij „ZMIENIŁO SIĘ”. Test robisz na MFD na stole, nie w jeżdżącym aucie.")).pack(anchor="w")
        r = ttk.Frame(f); r.pack(fill="x", pady=6)
        ttk.Label(r, text="Czas na krok [s]:").pack(side="left")
        self.sek = tk.StringVar(value="10"); ttk.Entry(r, textvariable=self.sek, width=5).pack(side="left", padx=6)
        self.start_btn = ttk.Button(r, text="▶ Start", command=self.start_stop); self.start_btn.pack(side="left", padx=6)
        ttk.Button(r, text="⏭ Następny", command=self.nastepny).pack(side="left", padx=2)
        ttk.Button(r, text="⏮ Poprzedni", command=self.poprzedni).pack(side="left", padx=2)
        self.opis = tk.StringVar(value="Gotowy. Kliknij Start.")
        ttk.Label(f, textvariable=self.opis, font=("TkDefaultFont", 11, "bold"), wraplength=600, justify="left").pack(anchor="w", pady=8)
        self.postep = tk.StringVar(value=""); ttk.Label(f, textvariable=self.postep).pack(anchor="w")
        b = ttk.Frame(f); b.pack(fill="x", pady=6)
        ttk.Button(b, text="✔ ZMIENIŁO SIĘ", command=self.trafienie).pack(side="left", padx=4)
        ttk.Button(b, text="Wyłącz test (przywróć)", command=self.wylacz).pack(side="left", padx=4)
        ttk.Label(f, text="Zaznaczone trafienia:").pack(anchor="w", pady=(10, 0))
        self.lb = tk.Listbox(f, height=10); self.lb.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.zamknij)

    def ustaw(self):
        if not (0 <= self.i < len(self.lista)): self.silnik.test = None; return
        t = self.lista[self.i]; self.silnik.test = (t["id"], t["bajt"], t["xor"])
        self.opis.set(f"ID 0x{t['id']:X}  bajt {t['bajt']}:  odwracam {t['opis']}  (XOR 0x{t['xor']:02X})")
        self.postep.set(f"krok {self.i + 1} z {len(self.lista)}  –  tryb: {self.tryb}")

    def krok_auto(self):
        self.nastepny(auto=True)

    def nastepny(self, auto=False):
        if self.silnik.a is None:
            messagebox.showinfo("Most nie działa", "Najpierw kliknij Start w głównym oknie.", parent=self); self.zatrzymaj(); return
        self.i += 1
        if self.i >= len(self.lista):
            self.zatrzymaj(); self.silnik.test = None; self.opis.set("Koniec listy."); self.postep.set(""); return
        self.ustaw()
        if self.zadanie is not None or auto:
            self.zadanie = self.after(int(float(self.sek.get() or 10) * 1000), self.krok_auto)

    def poprzedni(self):
        self.i = max(self.i - 2, -1); self.nastepny()

    def start_stop(self):
        if self.zadanie is not None: self.zatrzymaj(); return
        self.start_btn.config(text="⏸ Pauza"); self.zadanie = self.after(1, self.krok_auto)

    def zatrzymaj(self):
        if self.zadanie is not None:
            try: self.after_cancel(self.zadanie)
            except Exception: pass
            self.zadanie = None
        self.start_btn.config(text="▶ Start")

    def trafienie(self):
        if not (0 <= self.i < len(self.lista)): return
        t = self.lista[self.i]; self.zatrzymaj()
        self.trafienia.append(t); self.lb.insert("end", f"ID 0x{t['id']:X} bajt {t['bajt']}  XOR 0x{t['xor']:02X}  ({t['opis']})")
        if self.tryb == "bajty":
            # doprecyzuj: pojedyncze bity tego bajtu
            self.zapas = (self.lista, self.i)
            m = t["xor"]
            self.lista = [dict(id=t["id"], bajt=t["bajt"], xor=1 << k, opis=f"bit {k}") for k in range(8) if m & (1 << k)]
            self.i = -1; self.tryb = f"doprecyzowanie bitów (ID 0x{t['id']:X}, bajt {t['bajt']})"
            self.opis.set("Trafienie! Teraz sprawdzam pojedyncze bity tego bajtu. Kliknij Start.")
        else:
            self.opis.set(f"Trafienie bitowe zapisane: ID 0x{t['id']:X} bajt {t['bajt']} {t['opis']}. Możesz wrócić do pełnej listy (Wyłącz test i otwórz okno ponownie).")
            self.silnik.test = None

    def wylacz(self):
        self.zatrzymaj(); self.silnik.test = None; self.opis.set("Test wyłączony – MFD dostaje oryginalne ramki.")

    def zamknij(self):
        self.zatrzymaj(); self.silnik.test = None; self.destroy()

class EdytorRamki(tk.Toplevel):
    """Edycja bajtow konkretnej ramki -> tworzy regule podmiany (bajty zmienione = nowe wartosci)."""
    def __init__(self, rodzic, kier, id_, ext, dane):
        super().__init__(rodzic); self.title(f"Edytor ramki ID {id_:X}"); self.transient(rodzic); self.grab_set()
        self.rodzic = rodzic; self.kier = kier; self.id_ = id_; self.ext = ext; self.orig = bytes(dane)
        f = ttk.Frame(self, padding=10); f.pack(fill="both", expand=True)
        ttk.Label(f, text=f"ID {id_:X}{'x' if ext else ''}   kierunek: {KIER_ETYKIETY[kier]}   DLC: {len(dane)}",
                  font=("TkDefaultFont", 10, "bold")).grid(row=0, column=0, columnspan=9, pady=(0, 8), sticky="w")
        self.ent = []
        n = max(len(dane), 1)
        for i in range(n):
            ttk.Label(f, text=f"B{i}").grid(row=1, column=i, padx=3)
            ttk.Label(f, text=f"{dane[i]:02X}" if i < len(dane) else "--", foreground="#666").grid(row=2, column=i, padx=3)
            v = tk.StringVar(value=f"{dane[i]:02X}" if i < len(dane) else "")
            e = ttk.Entry(f, textvariable=v, width=4, justify="center"); e.grid(row=3, column=i, padx=3, pady=2)
            self.ent.append(v)
        ttk.Label(f, text="oryginał", foreground="#666").grid(row=2, column=n, padx=6, sticky="w")
        ttk.Label(f, text="nowa wartość").grid(row=3, column=n, padx=6, sticky="w")
        self.tryb = tk.StringVar(value="wejscie")
        ttk.Radiobutton(f, variable=self.tryb, value="wejscie", text="podmieniaj tylko, gdy zmieniane bajty mają wartość oryginalną (np. 22 → 42)").grid(
            row=4, column=0, columnspan=9, sticky="w", pady=(10, 0))
        ttk.Radiobutton(f, variable=self.tryb, value="zawsze", text="podmieniaj zawsze (każda ramka o tym ID)").grid(row=5, column=0, columnspan=9, sticky="w")
        self.usun = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, variable=self.usun, text="zamiast zmiany – usuń tę ramkę (nie przesyłaj)").grid(row=6, column=0, columnspan=9, sticky="w", pady=(6, 0))
        ttk.Label(f, foreground="#555", text="Zmień tylko te bajty, które mają być inne – reszta zostanie bez zmian (??).").grid(
            row=7, column=0, columnspan=9, sticky="w", pady=6)
        b = ttk.Frame(f); b.grid(row=8, column=0, columnspan=9, pady=6)
        ttk.Button(b, text="Utwórz regułę", command=self.ok).pack(side="left", padx=6)
        ttk.Button(b, text="Anuluj", command=self.destroy).pack(side="left")

    def ok(self):
        try:
            nowe = []
            for i, v in enumerate(self.ent):
                t = v.get().strip()
                nowe.append(None if t == "" else int(t, 16))
            for x in nowe:
                if x is not None and not 0 <= x <= 255: raise ValueError("bajt poza zakresem")
        except ValueError as e:
            messagebox.showerror("Błąd", f"Niepoprawny bajt: {e}", parent=self); return
        r = regula_z_edycji(self.orig, nowe, self.tryb.get(), self.usun.get(), self.id_, self.ext, self.kier)
        if r is None: messagebox.showinfo("Brak zmian", "Nie zmieniono żadnego bajtu.", parent=self); return
        self.rodzic.dodaj_z_edytora(r); self.destroy()

class WyslijRamke(tk.Toplevel):
    """Reczne wyslanie ramki (jednorazowo lub cyklicznie) do wyswietlacza albo do auta."""
    def __init__(self, rodzic):
        super().__init__(rodzic); self.title("Wyślij ramkę"); self.transient(rodzic)
        self.rodzic = rodzic; self.zadanie = None
        self.v = dict(strona=tk.StringVar(value="do MFD"), id=tk.StringVar(value="390"), ext=tk.BooleanVar(value=False),
                      dane=tk.StringVar(value="F7 2B 11 0F FD FA 42 00"), okres=tk.StringVar(value="100"))
        f = ttk.Frame(self, padding=10); f.pack()
        def w(i, t, widget): ttk.Label(f, text=t).grid(row=i, column=0, sticky="e", padx=4, pady=4); widget.grid(row=i, column=1, sticky="we", padx=4)
        w(0, "Wyślij:", ttk.Combobox(f, textvariable=self.v["strona"], values=["do MFD", "do auta"], state="readonly"))
        w(1, "ID (hex):", ttk.Entry(f, textvariable=self.v["id"], width=12))
        w(2, "", ttk.Checkbutton(f, text="ID rozszerzone (29-bit)", variable=self.v["ext"]))
        w(3, "Dane (hex):", ttk.Entry(f, textvariable=self.v["dane"], width=34))
        w(4, "Okres [ms] (0 = raz):", ttk.Entry(f, textvariable=self.v["okres"], width=8))
        ttk.Label(f, foreground="#a00", text="Uwaga: „do auta” wstrzykuje ramkę do magistrali samochodu.").grid(row=5, column=0, columnspan=2, pady=4)
        b = ttk.Frame(f); b.grid(row=6, column=0, columnspan=2, pady=6)
        self.btn = ttk.Button(b, text="Wyślij", command=self.wyslij); self.btn.pack(side="left", padx=6)
        ttk.Button(b, text="Stop / zamknij", command=self.zamknij).pack(side="left")
        self.protocol("WM_DELETE_WINDOW", self.zamknij)

    def pobierz(self):
        wz = parsuj_wzorzec(self.v["dane"].get(), dozwol_maske=False)
        if any(x is None for x in wz): raise ValueError("w danych nie może być ??")
        return ("mfd" if self.v["strona"].get() == "do MFD" else "auto"), int(self.v["id"].get(), 16), self.v["ext"].get(), bytes(x[0] for x in wz), int(self.v["okres"].get() or 0)

    def wyslij(self):
        if self.zadanie: self.zatrzymaj_cykl(); return
        try:
            self.args = self.pobierz()
            self.rodzic.silnik.wstrzyknij(*self.args[:4])
        except Exception as e:
            messagebox.showerror("Błąd", str(e), parent=self); return
        if self.args[4] > 0:
            self.btn.config(text="■ Zatrzymaj cykl"); self.zadanie = self.after(max(self.args[4], 5), self.cykl)

    def cykl(self):
        try: self.rodzic.silnik.wstrzyknij(*self.args[:4])
        except Exception as e:
            self.zatrzymaj_cykl(); messagebox.showerror("Błąd", str(e), parent=self); return
        self.zadanie = self.after(max(self.args[4], 5), self.cykl)

    def zatrzymaj_cykl(self):
        if self.zadanie: self.after_cancel(self.zadanie); self.zadanie = None
        self.btn.config(text="Wyślij")

    def zamknij(self):
        self.zatrzymaj_cykl(); self.destroy()

if __name__ == "__main__":
    Okno().mainloop()
