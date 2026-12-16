# Mayoi VPN

App de bandeja pra Windows que faz **só o Discord** sair por um servidor WireGuard nos EUA. O resto do PC continua com o seu IP normal.

## Requisitos

- Windows com permissão de administrador
- [WireGuard para Windows](https://www.wireguard.com/install/), instalado na pasta padrão
- Um arquivo `.conf` de um servidor nos EUA

## Como pegar o .conf (Proton VPN)

1. Crie uma conta em [account.protonvpn.com](https://account.protonvpn.com)
2. Vá em **Downloads → WireGuard configuration**
3. Dê um nome e marque **Windows**
4. Escolha um servidor **US-FREE**
5. Clique em **Create** e depois em **Download**

## Como usar

1. Abra o `MayoiVPN.exe` e aceite o pedido de administrador
2. Clique em **Escolher arquivo .conf**
3. Clique em **Conectar**

Por padrão o Discord reinicia ao conectar e desconectar. Dá pra desligar no menu `•••`. O **X** só esconde a janela; pra desconectar, use **Desconectar** ou **Sair**.

## Compilar

Precisa de Python 3 e da pasta `assets` com `icone.ico` e `feliz.png`.

```bat
build.bat
```

O executável sai em `dist\MayoiVPN.exe`.

Pra rodar direto pelo código, num terminal como administrador:

```bat
pip install pillow pystray psutil
python vpn_mayoi.py
```

## Como funciona

- Gera uma cópia do seu `.conf` com `Table = off`, então o WireGuard não leva todo o tráfego pro túnel
- Adiciona rotas só pros IPs do Discord e atualiza essas rotas enquanto está conectado
- Confere o país de saída pelo [ipinfo.io](https://ipinfo.io)

## Limitações

- Só roteia IPv4; conexões IPv6 ficam fora do túnel
- Outros sites que usem o mesmo IP do Discord também passam pelo túnel
- Não é uma ferramenta de anonimato
- Antivírus podem marcar o `.exe` (PyInstaller, sem assinatura digital)

## Segurança

O `.conf` tem sua chave privada. **Nunca suba esse arquivo pro Git.** Adicione ao `.gitignore`:

```gitignore
*.conf
dist/
build/
*.spec
```
