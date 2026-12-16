"""Mayoi VPN: túnel WireGuard com saída nos EUA, só pro Discord, minimalista, na bandeja.

O resto do computador continua usando o seu IP normal. Só o tráfego do Discord
(gateway, API, CDN e servidores de voz) é roteado pelo túnel.

Precisa de: WireGuard para Windows instalado + um arquivo .conf de servidor nos EUA.
Roda como administrador (o build.bat já configura isso).
"""
import ctypes
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
from ctypes import wintypes
from tkinter import filedialog

import psutil
import pystray
from PIL import Image, ImageDraw, ImageTk
from pystray import Menu
from pystray import MenuItem as Item

# ---------- caminhos e constantes ----------
def asset(nome):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", nome)

PASTA = os.path.join(os.environ.get("APPDATA", "."), "MayoiVPN")
os.makedirs(PASTA, exist_ok=True)
TUNEL = "mayoi_us"
CONF_ORIG = os.path.join(PASTA, "original.conf")   # o .conf que você escolheu (intocado)
CONF = os.path.join(PASTA, TUNEL + ".conf")        # cópia ajustada que o WireGuard usa
CFG = os.path.join(PASTA, "config.json")
WG = r"C:\Program Files\WireGuard\wireguard.exe"
SEM_JANELA = 0x08000000

# O que vai pelo túnel (split por destino):
# - bloco de IPs do próprio Discord (servidores de voz, AS49544)
DISCORD_REDES = ["66.22.192.0/18"]
# - domínios do Discord, resolvidos pra IPs e roteados individualmente
DISCORD_DOMINIOS = [
    "discord.com", "discord.gg", "gateway.discord.gg", "discordapp.com",
    "cdn.discordapp.com", "media.discordapp.net", "dl.discordapp.net",
    "images-ext-1.discordapp.net", "latency.discord.media",
    "status.discord.com", "updates.discord.com",
]

# ---------- paleta (painel escuro, linhas com barra de status) ----------
BG = "#0F0F10"
LINHA = "#181819"
BORDA = "#222224"
TEXTO = "#EDEDEF"
MUDO = "#77777C"
CORES = {"ok": "#3FCF7A", "aviso": "#F2B824", "falha": "#F0484F"}
SIMBOLOS = {"ok": "✓", "aviso": "⚠", "falha": "✕"}
LARG, ALT = 300, 376       # tamanho do painel (em 100% de escala)
SS = 4                     # superamostragem pras bordas ficarem lisas

# ---------- sistema ----------
def wg(*args):
    return subprocess.run([WG, *args], capture_output=True, text=True, creationflags=SEM_JANELA)

def tunel_ativo():
    r = subprocess.run(["sc", "query", f"WireGuardTunnel${TUNEL}"],
                       capture_output=True, text=True, creationflags=SEM_JANELA)
    return "RUNNING" in r.stdout

def interface_existe():
    r = subprocess.run(["netsh", "interface", "show", "interface", f"name={TUNEL}"],
                       capture_output=True, text=True, creationflags=SEM_JANELA)
    return r.returncode == 0

def rota_add(prefixo):
    """Manda esse IP/rede pelo túnel (rota some sozinha quando o túnel cai)."""
    return subprocess.run(
        ["netsh", "interface", "ipv4", "add", "route", f"prefix={prefixo}",
         f"interface={TUNEL}", "nexthop=0.0.0.0", "metric=1", "store=active"],
        capture_output=True, text=True, creationflags=SEM_JANELA)

def rota_del(prefixo):
    return subprocess.run(
        ["netsh", "interface", "ipv4", "delete", "route", f"prefix={prefixo}",
         f"interface={TUNEL}"],
        capture_output=True, text=True, creationflags=SEM_JANELA)

def gerar_conf():
    """Cria o .conf de trabalho a partir do original: sem rota padrão, sem DNS do túnel.

    Table = off  -> o WireGuard não joga todo o tráfego no túnel (nem ativa o kill-switch);
                    quem decide o que passa por ele são as rotas que o app adiciona.
    Devolve o host do Endpoint (pra nunca rotear o próprio servidor VPN pelo túnel).
    """
    saida, secao, endpoint = [], "", None
    with open(CONF_ORIG, encoding="utf-8-sig") as f:
        linhas = f.read().splitlines()
    for linha in linhas:
        s = linha.strip()
        if s.startswith("["):
            secao = s.strip("[]").strip().lower()
            saida.append(s)
            if secao == "interface":
                saida.append("Table = off")
            continue
        chave = s.split("=", 1)[0].strip().lower() if "=" in s else ""
        if chave in ("dns", "table", "preup", "postup", "predown", "postdown"):
            continue
        if secao == "peer" and chave == "allowedips":
            saida.append("AllowedIPs = 0.0.0.0/0")
            continue
        if secao == "peer" and chave == "endpoint":
            endpoint = s.split("=", 1)[1].strip().rsplit(":", 1)[0].strip("[]")
        saida.append(linha)
    with open(CONF, "w", encoding="utf-8") as f:
        f.write("\n".join(saida) + "\n")
    return endpoint

def resolver_discord():
    """IPv4 atuais dos domínios do Discord."""
    ips = set()
    for dom in DISCORD_DOMINIOS:
        try:
            for info in socket.getaddrinfo(dom, 443, socket.AF_INET, socket.SOCK_STREAM):
                ips.add(info[4][0])
        except Exception:
            pass
    return ips

def ips_do_discord_agora():
    """IPs públicos (IPv4) com que o Discord está conectado por TCP neste momento."""
    pids = set()
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() == "discord.exe":
            pids.add(p.pid)
    ips = set()
    if not pids:
        return ips
    for c in psutil.net_connections(kind="tcp"):
        if c.pid in pids and c.raddr and c.status == psutil.CONN_ESTABLISHED:
            ip = c.raddr.ip
            if ":" in ip:
                continue
            a = ipaddress.ip_address(ip)
            if a.is_private or a.is_loopback or a.is_link_local:
                continue
            ips.add(ip)
    return ips

def consultar_ip():
    with urllib.request.urlopen("https://ipinfo.io/json", timeout=8) as r:
        d = json.load(r)
    return d.get("ip", "?"), d.get("country", "?"), d.get("city", "")

def area_util():
    r = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
    return r.left, r.top, r.right, r.bottom

def discord_aberto():
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Discord.exe"],
                       capture_output=True, text=True, creationflags=SEM_JANELA)
    return "Discord.exe" in r.stdout

def reiniciar_discord():
    """Fecha o Discord e abre de novo (sem admin, pelo atalho do menu Iniciar)."""
    if not discord_aberto():
        return False
    subprocess.run(["taskkill", "/F", "/IM", "Discord.exe"],
                   capture_output=True, creationflags=SEM_JANELA)
    time.sleep(2)
    atalho = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                          "Start Menu", "Programs", "Discord Inc", "Discord.lnk")
    update = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Discord", "Update.exe")
    if os.path.exists(atalho):
        subprocess.Popen(["explorer.exe", atalho], creationflags=SEM_JANELA)
    elif os.path.exists(update):
        subprocess.Popen([update, "--processStart", "Discord.exe"], creationflags=SEM_JANELA)
    else:
        return False
    return True


class App(tk.Tk):
    def __init__(self):
        try:                                   # texto nítido com escala do Windows
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        super().__init__()
        self.withdraw()
        self.title("Mayoi VPN")
        self.configure(bg=BG)
        self.overrideredirect(True)            # sem a barra de título do Windows
        self.k = self.winfo_fpixels("1i") / 96

        # versões antigas guardavam o .conf direto em mayoi_us.conf
        if not os.path.exists(CONF_ORIG) and os.path.exists(CONF):
            try:
                shutil.copyfile(CONF, CONF_ORIG)
            except Exception:
                pass

        try:
            self.cfg = json.load(open(CFG, encoding="utf-8"))
        except Exception:
            self.cfg = {"discord": True}
        self.conectado = False
        self.ocupado = False
        self.rotas = set()
        self.trava = threading.Lock()
        self.parar = None
        self.ip_servidor = None
        self.estado = ("Desconectada", "Seu IP real está visível", False)
        self.arraste = (0, 0)

        self.cv = tk.Canvas(self, width=self.px(LARG), height=self.px(ALT), bg=BG,
                            highlightthickness=0, bd=0)
        self.cv.pack()
        self.cv.bind("<ButtonPress-1>", self.pegar)
        self.cv.bind("<B1-Motion>", self.arrastar)

        try:
            im = Image.open(asset("icone.ico")).convert("RGBA")
            d = self.px(18)
            self.icone = ImageTk.PhotoImage(im.resize((d, d), Image.LANCZOS))
        except Exception:
            self.icone = None

        self.reiniciar_var = tk.BooleanVar(value=self.cfg.get("discord", True))
        self.menu = tk.Menu(self, tearoff=0, bg=LINHA, fg=TEXTO, bd=0,
                            activebackground=BORDA, activeforeground=TEXTO,
                            selectcolor=TEXTO, font=("Segoe UI", 9))
        self.menu.add_checkbutton(label="Reiniciar o Discord ao conectar",
                                  variable=self.reiniciar_var, command=self.salvar_cfg)
        self.menu.add_command(label="Trocar arquivo .conf", command=self.escolher_conf)
        self.menu.add_separator()
        self.menu.add_command(label="Sair", command=self.sair)

        self.bind("<Escape>", lambda e: self.esconder())
        self.desenhar()
        self.iniciar_bandeja()
        self.after(100, self.mostrar_canto)
        threading.Thread(target=self.sincronizar, daemon=True).start()

    # ---------- janela ----------
    def px(self, v):
        return int(round(v * self.k))

    def fonte(self, tam, negrito=False):
        if negrito:
            return ("Segoe UI", -self.px(tam), "bold")
        return ("Segoe UI", -self.px(tam))

    def pegar(self, e):
        self.arraste = (e.x, e.y) if e.y < self.px(46) else None

    def arrastar(self, e):
        if self.arraste:
            self.geometry(f"+{e.x_root - self.arraste[0]}+{e.y_root - self.arraste[1]}")

    def esconder(self):
        self.withdraw()

    def mostrar_canto(self):
        """Abre sempre no canto inferior direito, em cima da bandeja."""
        _, _, dir_, baixo = area_util()
        w, h = self.px(LARG), int(self.cv.cget("height"))
        m = self.px(12)
        self.geometry(f"{w}x{h}+{dir_ - w - m}+{baixo - h - m}")
        self.deiconify()
        self.attributes("-topmost", True)
        self.update_idletasks()
        self.arredondar()
        self.lift()
        self.focus_force()

    def arredondar(self):
        """Recorta a janela com cantos redondos (funciona no Windows 10 e 11)."""
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            w, h, r = self.px(LARG), int(self.cv.cget("height")), self.px(16)
            rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, r, r)
            ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True)
        except Exception:
            pass

    # ---------- bandeja ----------
    def iniciar_bandeja(self):
        im = Image.open(asset("feliz.png")).convert("RGBA")
        q = min(im.size)
        im = im.crop(((im.size[0] - q) // 2, (im.size[1] - q) // 2,
                      (im.size[0] + q) // 2, (im.size[1] + q) // 2)).resize((64, 64))
        menu = Menu(
            Item("Abrir", lambda i, it: self.after(0, self.mostrar_canto), default=True),
            Item(lambda it: "Desconectar" if self.conectado else "Conectar",
                 lambda i, it: self.after(0, self.alternar)),
            Item("Sair", lambda i, it: self.after(0, self.sair)),
        )
        self.tray = pystray.Icon("MayoiVPN", im, "Mayoi VPN", menu)
        self.tray.run_detached()

    def sair(self):
        def f():
            self.parar_monitor()
            if tunel_ativo():
                wg("/uninstalltunnelservice", TUNEL)
            self.tray.stop()
            self.after(0, self.destroy)
        threading.Thread(target=f, daemon=True).start()

    # ---------- desenho ----------
    def ui(self, fn):
        self.after(0, fn)

    def pintar(self, w, h, desenho):
        """Desenha formas em alta resolução e reduz (o Canvas do Tk serrilha as bordas)."""
        e = self.k * SS
        im = Image.new("RGBA", (self.px(w) * SS, self.px(h) * SS), (0, 0, 0, 0))
        desenho(ImageDraw.Draw(im), lambda *v: [n * e for n in v], e)
        foto = ImageTk.PhotoImage(im.resize((self.px(w), self.px(h)), Image.LANCZOS))
        self.fotos.append(foto)
        return foto

    def forma(self, x, y, w, h, desenho, tags=()):
        self.cv.create_image(self.px(x), self.px(y), anchor="nw",
                             image=self.pintar(w, h, desenho), tags=tags)

    def linha(self, y, nome, st):
        def f(d, v, e):
            d.rounded_rectangle(v(0, 0, 266, 32), 10 * e, fill=LINHA, outline=BORDA,
                                width=round(e))
            d.rounded_rectangle(v(1, 6, 4, 26), 1.5 * e, fill=CORES[st])
            cor, grosso = CORES[st], round(1.8 * e)
            if st == "falha":
                d.line(v(246, 13, 253, 20), fill=cor, width=grosso)
                d.line(v(253, 13, 246, 20), fill=cor, width=grosso)
            elif st == "ok":
                d.line(v(245, 16.5, 248.5, 20, 255, 12.5), fill=cor, width=grosso, joint="curve")
            else:
                d.line(v(250, 10.5, 256, 21, 244, 21, 250, 10.5), fill=cor,
                       width=round(1.4 * e), joint="curve")
                d.line(v(250, 14.5, 250, 17.5), fill=cor, width=round(1.4 * e))
                d.ellipse(v(249.3, 18.6, 250.7, 20), fill=cor)
        self.forma(17, y, 266, 32, f)
        self.texto(32, y + 16, nome, 12.5, negrito=True)

    def texto(self, x, y, txt, tam=13, cor=TEXTO, negrito=False, ancora="w", **kw):
        return self.cv.create_text(self.px(x), self.px(y), text=txt, fill=cor, anchor=ancora,
                                   font=self.fonte(tam, negrito), **kw)

    def clicavel(self, tag, acao):
        self.cv.tag_bind(tag, "<ButtonRelease-1>", lambda e: acao())
        self.cv.tag_bind(tag, "<Enter>", lambda e: self.cv.configure(cursor="hand2"))
        self.cv.tag_bind(tag, "<Leave>", lambda e: self.cv.configure(cursor=""))

    def checagens(self):
        titulo, detalhe, erro = self.estado
        ligado = "ok" if self.conectado else "aviso" if self.ocupado else "falha"
        if self.conectado and not erro:
            eua = "ok" if detalhe.startswith("Só") else "aviso"
        else:
            eua = "aviso" if self.ocupado else "falha"
        return [("WireGuard instalado", "ok" if os.path.exists(WG) else "falha"),
                ("Arquivo .conf do servidor", "ok" if os.path.exists(CONF_ORIG) else "falha"),
                ("Túnel ativo", ligado),
                ("Saída nos EUA", eua),
                ("Só o Discord no túnel", ligado)]

    def desenhar(self):
        cv = self.cv
        cv.delete("all")
        self.fotos = []
        titulo, detalhe, erro = self.estado
        alt = ALT + (40 if erro else 0)       # só cresce quando tem erro pra mostrar
        cv.configure(height=self.px(alt))
        self.forma(0, 0, LARG, alt, lambda d, v, e: (
            d.rounded_rectangle(v(0, 0, LARG, alt), 8 * e, fill=BG, outline=BORDA, width=round(e)),
            d.line(v(0, 37, LARG, 37), fill=BORDA, width=round(e))))

        # cabeçalho
        if self.icone:
            cv.create_image(self.px(21), self.px(19), image=self.icone)
        self.texto(35, 19, "M A Y O I   V P N", 10.5, negrito=True)
        for x, simbolo, tag, acao in ((245, "•••", "menu", self.abrir_menu),
                                      (280, "✕", "fechar", self.esconder)):
            self.forma(x - 13, 6, 26, 26,
                       lambda d, v, e: d.rectangle(v(0, 0, 26, 26), fill=BG), tags=tag)
            self.texto(x, 19, simbolo, 9 if tag == "menu" else 12, MUDO, True, "center", tags=tag)
            self.clicavel(tag, acao)

        self.texto(17, 54, "STATUS DA CONEXÃO", 10.5, MUDO)

        linhas = detalhe.split("\n")
        ip = linhas[1] if detalhe.startswith("Só") and len(linhas) > 1 else None
        checagens = self.checagens()
        checagens.append((f"IP de saída  {ip}" if ip else "IP real oculto",
                          checagens[2][1]))
        for i, (nome, st) in enumerate(checagens):
            self.linha(70 + i * 37, nome, st)

        if erro:
            self.texto(150, 312, f"{titulo}: {detalhe}", 10.5, CORES["falha"],
                       ancora="center", justify="center", width=self.px(262))

        # botão de baixo
        if self.ocupado:
            rotulo, acao = titulo, None
        elif self.conectado:
            rotulo, acao = "Desconectar", self.alternar
        elif not os.path.exists(CONF_ORIG):
            rotulo, acao = "Escolher arquivo .conf", self.escolher_conf
        else:
            rotulo, acao = "Conectar", self.alternar
        yb = alt - 62
        self.forma(24, yb, 252, 36, lambda d, v, e: d.rounded_rectangle(
            v(0, 0, 252, 36), 4 * e, fill=LINHA, outline=BORDA, width=round(e)), tags="botao")
        self.texto(150, yb + 18, rotulo, 12.5, TEXTO if acao else MUDO, True, "center",
                   tags="botao")
        cv.configure(cursor="")
        if acao:
            self.clicavel("botao", acao)
        else:
            for ev in ("<ButtonRelease-1>", "<Enter>"):
                cv.tag_unbind("botao", ev)
        if self.winfo_viewable():             # reajusta a janela se a altura mudou
            self.geometry(f"{self.px(LARG)}x{self.px(alt)}")
            self.arredondar()

    def abrir_menu(self):
        self.menu.tk_popup(*self.winfo_pointerxy())

    def mostrar(self, conectado, titulo, detalhe, erro=False):
        def f():
            self.conectado = conectado
            self.estado = (titulo, detalhe, erro)
            self.ocupado = False
            self.desenhar()
            self.tray.title = f"Mayoi VPN: {titulo}"
            self.tray.update_menu()
        self.ui(f)

    def trabalhando(self, texto):
        self.ocupado = True
        def f():
            self.estado = (texto, "Aguarde um instante", False)
            self.desenhar()
        self.ui(f)

    def salvar_cfg(self):
        self.cfg["discord"] = bool(self.reiniciar_var.get())
        try:
            json.dump(self.cfg, open(CFG, "w", encoding="utf-8"))
        except Exception:
            pass

    # ---------- roteamento só do Discord ----------
    def rotear(self, prefixo):
        with self.trava:
            if prefixo in self.rotas:
                return
            self.rotas.add(prefixo)
        rota_add(prefixo)

    def semear_rotas(self):
        """Rotas iniciais: bloco de voz do Discord + IPs atuais dos domínios."""
        for rede in DISCORD_REDES:
            self.rotear(rede)
        redes = [ipaddress.ip_network(r) for r in DISCORD_REDES]
        for ip in resolver_discord():
            if ip == self.ip_servidor:
                continue
            if any(ipaddress.ip_address(ip) in r for r in redes):
                continue
            self.rotear(ip + "/32")

    def monitorar(self, parar):
        """Enquanto conectado, pega IPs novos do Discord e manda pelo túnel."""
        n = 0
        while not parar.is_set():
            try:
                if n % 10 == 0:               # a cada ~30 s re-resolve os domínios
                    self.semear_rotas()
                for ip in ips_do_discord_agora():
                    if ip != self.ip_servidor:
                        self.rotear(ip + "/32")
            except Exception:
                pass
            n += 1
            parar.wait(3)

    def iniciar_monitor(self):
        self.parar_monitor()
        self.parar = threading.Event()
        threading.Thread(target=self.monitorar, args=(self.parar,), daemon=True).start()

    def parar_monitor(self):
        if self.parar is not None:
            self.parar.set()
            self.parar = None
        with self.trava:
            self.rotas.clear()

    def ativar_rotas(self):
        with self.trava:
            self.rotas.clear()
        self.semear_rotas()
        self.iniciar_monitor()

    # ---------- ações ----------
    def escolher_conf(self):
        if tunel_ativo():
            self.estado = (self.estado[0], "Desconecte antes de trocar o arquivo.", False)
            self.desenhar()
            return
        caminho = filedialog.askopenfilename(title="Arquivo .conf do WireGuard",
                                             filetypes=[("WireGuard", "*.conf")])
        if caminho:
            shutil.copyfile(caminho, CONF_ORIG)
            self.desenhar()

    def alternar(self):
        if self.ocupado:
            return
        threading.Thread(target=self.desconectar if tunel_ativo() else self.conectar,
                         daemon=True).start()

    def conectar(self):
        if not os.path.exists(WG):
            self.mostrar(False, "Sem WireGuard", "Instale o WireGuard para Windows.", True)
            return
        if not os.path.exists(CONF_ORIG):
            self.mostrar(False, "Falta o .conf", "Escolha o arquivo do servidor.", True)
            return
        self.trabalhando("Conectando...")
        try:
            endpoint = gerar_conf()
        except Exception as e:
            self.mostrar(False, "Erro no .conf", str(e)[:90], True)
            return
        self.ip_servidor = None
        if endpoint:
            try:
                self.ip_servidor = socket.gethostbyname(endpoint)
            except Exception:
                pass
        r = wg("/installtunnelservice", CONF)
        if r.returncode != 0:
            self.mostrar(False, "Não conectou", (r.stderr or r.stdout or "Erro").strip()[:90], True)
            return
        for _ in range(20):                    # espera a interface do túnel aparecer
            if interface_existe():
                break
            time.sleep(0.5)
        self.ativar_rotas()
        self.verificar()

    def verificar(self, reiniciar=True):
        """Confere se a saída do túnel é nos EUA (rota temporária só pro ipinfo.io)."""
        time.sleep(2)
        temp = set()
        try:
            for info in socket.getaddrinfo("ipinfo.io", 443, socket.AF_INET, socket.SOCK_STREAM):
                temp.add(info[4][0])
        except Exception:
            pass
        for t in temp:
            rota_add(t + "/32")
        try:
            ip, pais, cidade = consultar_ip()
        except Exception:
            self.mostrar(True, "Conectada", "Não consegui checar o IP.")
            return
        finally:
            for t in temp:
                rota_del(t + "/32")
        if pais != "US":
            self.mostrar(True, f"Saindo por {pais}", "Esse servidor não é dos EUA.", True)
            return
        extra = ""
        if reiniciar and self.cfg.get("discord", True) and reiniciar_discord():
            extra = "\nDiscord reiniciado"
        self.mostrar(True, "Conectada", f"Só o Discord · EUA\n{ip}{extra}")

    def desconectar(self):
        self.trabalhando("Desconectando...")
        self.parar_monitor()
        wg("/uninstalltunnelservice", TUNEL)
        extra = ""
        if self.cfg.get("discord", True) and reiniciar_discord():
            extra = "\nDiscord reiniciado"
        self.mostrar(False, "Desconectada", "Seu IP real está visível" + extra)

    def sincronizar(self):
        if tunel_ativo():
            self.trabalhando("Verificando...")
            try:
                endpoint = gerar_conf() if os.path.exists(CONF_ORIG) else None
                if endpoint:
                    self.ip_servidor = socket.gethostbyname(endpoint)
            except Exception:
                pass
            self.ativar_rotas()
            self.verificar(reiniciar=False)


if __name__ == "__main__":
    App().mainloop()
