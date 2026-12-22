# Flow — Copiar/Colar Multi-PC, Áudio e Mouse/Teclado na Rede Local

Programa em Python para Windows com arquitetura **Host + múltiplos Clientes** (sem limite de computadores) na mesma rede local:

- **Área de transferência (Clipboard) multi-PC:** tudo que for copiado (`Ctrl+C`) em **qualquer** computador (Host ou Cliente) — texto, imagem, arquivo ou pasta — é sincronizado automaticamente com o Host e todos os outros Clientes conectados.
- **Ouvir o alto-falante dos Clientes (Áudio):** o **Host** recebe e reproduz em tempo real o som que está tocando nos alto-falantes dos **Clientes** (captura via WASAPI Loopback).
- **Mouse e Teclado compartilhados (estilo Input Leap — base):** o **Host** controla os **Clientes** como se fossem telas extras à direita. Ao levar o mouse até a borda direita do Host, o cursor e o teclado passam para o Cliente #1 (e dele para o Cliente #2, etc.); voltando pela borda esquerda (ou apertando `ScrollLock` / `Pause`), o controle volta ao Host.

## Estrutura do projeto

- `main.py` — Ponto de entrada (abre a janela gráfica por padrão; `--cli` usa o modo terminal).
- `flow/gui.py` — Interface gráfica (Tkinter) com menu `Flow`, seletor Host/Cliente, toggles de funções e botões Iniciar/Parar/Reiniciar.
- `flow/config.py` — Persistência de configurações em `%APPDATA%\Flow\config.json` e início automático no Windows.
- `flow/logger.py` — Gerenciador de logs em memória e em arquivo (`%APPDATA%\Flow\flow.log`).
- `flow/tray.py` — Ícone nativo na bandeja do sistema do Windows (`Shell_NotifyIconW`).
- `flow/service.py` — Orquestrador de início/parada/reinício dos serviços Host e Cliente.
- `flow/clipboard_hub.py` — Sincronização hub-and-spoke do Clipboard entre Host e múltiplos Clientes.
- `flow/clipboard_win.py` — Leitura e escrita nativa no Windows (`CF_UNICODETEXT`, `CF_DIB`, `CF_HDROP`).
- `flow/audio_stream.py` — Streaming de áudio WASAPI loopback (`Clientes -> Host`).
- `flow/input_kvm.py` — Captura de mouse/teclado no Host (hooks Win32) e protocolo de rede (`Host -> Clientes`).
- `flow/input_injector.py` — Injetor nativo no Cliente: `SendInput` absoluto em toda a área virtual (multi-monitor), movimento relativo opcional, thread dedicada de alta prioridade e cursor nativo visível sem mouse físico (MouseKeys, igual ao Input Leap).
- `flow/protocol.py` — Protocolo binário TCP para textos, imagens e arquivos/pastas.
- `flow/discovery.py` — Descoberta automática de Hosts na rede local via UDP.
- `tests/test_flow.py` — Testes automatizados.

## Instalação

Para o compartilhamento de **áudio**, instale a dependência:

```bash
pip install -r requirements.txt
```

*(O compartilhamento de Copiar e Colar funciona apenas com a biblioteca padrão do Python, mesmo sem instalar nada.)*

## Como usar

Nos computadores, execute:

```bash
python main.py
```

1. No computador principal, escolha **`1) Host`**. Ele exibirá o IP local e aguardará conexões.
2. Nos demais computadores (quantos quiser), escolha **`2) Cliente`**, selecione o Host na lista encontrada ou digite o IP do Host.

### Atalhos por linha de comando

- Iniciar direto como Host:
  ```bash
  python main.py --role host
  ```
- Iniciar direto como Cliente conectando em um IP:
  ```bash
  python main.py --role client --host 192.168.1.50
  ```
- Usar apenas Clipboard (sem áudio):
  ```bash
  python main.py --no-audio
  ```
- Desativar compartilhamento de mouse/teclado:
  ```bash
  python main.py --no-input
  ```
- Cliente sem mouse físico — controle de como o cursor nativo é mantido visível (`always` é o padrão):
  ```bash
  python main.py --role client --host 192.168.1.50 --mousekeys always
  ```
- Host enviando movimento relativo (jogos/apps 3D):
  ```bash
  python main.py --role host --relative-mouse
  ```
- Autoteste do cursor nativo no próprio PC (desenha um círculo e mostra o estado do cursor):
  ```bash
  python -m flow.input_injector --mousekeys always
  ```

> **Cursor no Cliente sem mouse físico:** enquanto o cursor do Host está na tela do Cliente, o Flow liga temporariamente o *MouseKeys* do Windows (a mesma técnica do Input Leap) para o ponteiro nativo ser desenhado. Ele é restaurado ao sair da tela/encerrar. Enquanto ativo, com **NumLock desligado** o teclado numérico do Cliente move o mouse.

> **Firewall do Windows:** no computador **Host**, permita o acesso nas portas TCP `50505` (Clipboard), TCP `50507` (Áudio), TCP `50508` (Mouse/Teclado) e UDP `50506` (Descoberta).

## Testes

```bash
python -m unittest discover -s tests -v
```
