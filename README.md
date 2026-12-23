# Flow — KVM Multi-PC (Mouse/Teclado, Atalhos, Áudio e Clipboard) na Rede Local

Aplicativo em Python para Windows com arquitetura **Host + múltiplos Clientes** (sem limite de computadores) na mesma rede local, inspirado no Input Leap:

- **Mouse e Teclado compartilhados (`Input (Telas)`):** o **Host** controla os **Clientes** como monitores extras, com grade configurável **3×6** e detecção automática de múltiplos monitores. Injeção nativa via `SendInput` (`VIRTUALDESK`) em thread dedicada de alta prioridade, mantendo o cursor real do Windows visível mesmo sem mouse físico (*MouseKeys*).
- **Atalhos (`Atalhos` / Hotkeys):** crie atalhos com **qualquer tecla do teclado** (`A–Z`, `0–9`, `F1–F22`, pontuação/ABNT2 e US como `'` e `` ` ``, numpad e teclas de mídia), **botões do mouse** (`MOUSE3`, `MOUSE4`, `MOUSE5`) ou **combos só de modificadores** (ex.: `Alt+Shift`, `Ctrl+Shift`). Cada atalho pode rodar em qualquer tela ou **somente em telas específicas**, com execução assíncrona (`FlowHotkeyWorker`) para não travar os hooks do Windows.
  - **Ações disponíveis:**
    - `Pressione a tecla de atalho`, `Solte a tecla de atalho` ou `Pressione e solte a tecla de atalho` — aceita qualquer tecla do teclado (`F1–F22`, etc.) ou **botão do mouse (`MOUSE1–MOUSE5`)**, com opção **`somente nessas telas`** (ex.: apertar um atalho em qualquer tela e disparar `F13` apenas no Host).
    - `Mude para tela` — teleporta mouse e teclado diretamente para o Host ou Cliente escolhido.
    - `Travar cursor na tela` (`alternar` / `ativar` / `desativar`) — impede o cursor de sair da tela atual (Host ou Cliente).
    - Fase de execução: ao **pressionar** ou ao **soltar** o atalho.
- **Ouvir o alto-falante dos Clientes (`Audio`):** o **Host** recebe e reproduz em tempo real o áudio dos **Clientes** via **WASAPI Loopback**, com controle individual de **volume (0–100%)** e **mute/desmute ao vivo**.
- **Área de transferência multi-PC (`Clipboarding`):** tudo que for copiado (`Ctrl+C`) em **qualquer** computador (Host ou Cliente) — **texto, imagem, arquivo ou pasta** — é sincronizado automaticamente entre o Host e todos os outros Clientes, com opção de **ativar/desativar por cliente** ao vivo.

---

## Interface Gráfica

- **Janela principal (`flow/ui/index.html`):** escolha entre **Host** (exibe os IPs com o padrão em destaque, acesso à **Configuração do servidor** e carregamento de arquivo de config) ou **Cliente** (exibe o nome do PC e campo para o IP do Host), toggles para **Inputs**, **Áudio** e **Clipboard**, botões **Iniciar/Parar** e **Reiniciar**, além de menu **Flow** (Configuração, Logs, Esconder para a bandeja, Sair).
- **Configuração (`flow/ui/config.html`):** nome do PC na rede, idioma, porta base, iniciar com o sistema, iniciar minimizado e nível de log salvo em arquivo.
- **Configurações do servidor (`flow/ui/server_config.html`):** abas **`Input (Telas)`**, **`Atalhos`**, **`Audio`** e **`Clipboarding`**.
- **Bandeja do sistema (System Tray):** fechar pelo `×` mantém o Flow rodando em segundo plano.

> Usa `pywebview` (Edge WebView2 no Windows) para a interface moderna, com fallback automático em Tkinter (`flow/gui.py`).

---

## Estrutura do Projeto

- `main.py` — Ponto de entrada (abre a GUI por padrão; `--cli` usa o modo terminal).
- `flow/webview_gui.py` — Ponte Python ↔ JS (`pywebview`) e gerenciamento das janelas nativas.
- `flow/ui/` — Interfaces HTML/CSS/JS (`index.html`, `config.html`, `server_config.html`).
- `flow/gui.py` — Interface gráfica alternativa em Tkinter e visualizador de logs.
- `flow/config.py` — Persistência em `%APPDATA%\Flow\config.json` (incluindo grade 3×6, preferências por cliente e hotkeys) e autostart no Windows.
- `flow/logger.py` — Logs thread-safe em memória e em `%APPDATA%\Flow\flow.log`.
- `flow/tray.py` — Ícone nativo na bandeja do sistema do Windows (`Shell_NotifyIconW`).
- `flow/service.py` — Orquestrador de início, parada e reinício dos serviços Host e Cliente e atualizações ao vivo.
- `flow/input_kvm.py` — Hooks Win32 (`WH_MOUSE_LL` / `WH_KEYBOARD_LL`), roteamento por grade 3×6, worker assíncrono de hotkeys (`FlowHotkeyWorker`) e protocolo de rede (`Host -> Clientes`).
- `flow/input_injector.py` — Injetor nativo no Cliente (`SendInput` absoluto `VIRTUALDESK` multi-monitor / relativo opcional) e `MouseKeysGuard` para cursor visível sem mouse físico.
- `flow/hotkeys.py` — Mapeamento Win32 VK (`F1–F24`, OEM/ABNT2 via `MapVirtualKeyW`, numpad, mídia, `MOUSE1–MOUSE5`), parser de combos e matcher (incluindo combos só de modificadores).
- `flow/audio_stream.py` — Streaming WASAPI loopback (`Clientes -> Host`) com ganho PCM e mute em tempo real por cliente.
- `flow/clipboard_hub.py` — Hub-and-spoke multi-PC com filtro individual de sincronização por cliente.
- `flow/clipboard_win.py` — Leitura e escrita nativa no Windows (`CF_UNICODETEXT`, `CF_DIB`, `CF_HDROP`).
- `flow/protocol.py` — Protocolo binário TCP para textos, imagens e arquivos/pastas.
- `flow/discovery.py` — Descoberta automática de Hosts na rede local via UDP.
- `tests/test_flow.py` — Suíte de testes automatizados (24 testes).

---

## Instalação

```bash
pip install -r requirements.txt
```

Dependências em `requirements.txt`:
- `pywebview>=5.0` — Interface gráfica HTML/CSS (Edge WebView2).
- `PyAudioWPatch>=0.2.12.6` — Captura e reprodução de áudio WASAPI Loopback.

*(O Clipboard e o KVM funcionam apenas com a biblioteca padrão do Python.)*

---

## Como usar

Nos computadores, execute:

```bash
python main.py
```

1. No computador principal, selecione **Host** (e clique em **Configuração do servidor** se quiser ajustar a grade **Input (Telas)**, criar **Atalhos**, ajustar **Audio** ou ligar/desligar **Clipboarding** por cliente).
2. Nos demais computadores (quantos quiser), selecione **Cliente**, informe o IP do Host e clique em **Iniciar**.

### Atalhos por linha de comando

- Abrir em modo terminal (CLI):
  ```bash
  python main.py --cli
  ```
- Iniciar direto como Host:
  ```bash
  python main.py --cli --role host
  ```
- Iniciar direto como Cliente conectando em um IP:
  ```bash
  python main.py --cli --role client --host 192.168.1.50
  ```
- Desativar áudio ou mouse/teclado:
  ```bash
  python main.py --cli --no-audio
  python main.py --cli --no-input
  ```
- Cliente sem mouse físico — controle do *MouseKeys* (`always` é o padrão):
  ```bash
  python main.py --cli --role client --host 192.168.1.50 --mousekeys always
  ```
- Host enviando movimento relativo (jogos/apps 3D):
  ```bash
  python main.py --cli --role host --relative-mouse
  ```
- Autoteste do cursor nativo no próprio PC:
  ```bash
  python -m flow.input_injector --mousekeys always
  ```

---

## Portas e Firewall do Windows

No computador **Host**, permita o tráfego nas seguintes portas (calculadas a partir da **Porta base** configurada, padrão `50505`):

| Serviço | Protocolo | Porta padrão |
| --- | --- | --- |
| Clipboard | TCP | `50505` |
| Descoberta | UDP | `50506` |
| Áudio | TCP | `50507` |
| Inputs (Mouse/Teclado) | TCP | `50508` |

> **Dica (Cursor no Cliente sem mouse físico):** enquanto o cursor do Host está na tela do Cliente, o Flow ativa temporariamente o *MouseKeys* do Windows (técnica do Input Leap) para manter o ponteiro nativo visível e o restaura ao sair ou encerrar.

> **Retorno rápido ao Host:** quando a trava de cursor está **desativada**, pressione `ScrollLock` ou `Pause` para voltar imediatamente ao Host.

---

## Testes

```bash
python -m unittest discover -s tests -v
```
