# Syncs — Copiar/Colar Multi-PC e Áudio na Rede Local

Programa em Python para Windows com arquitetura **Host + múltiplos Clientes** (sem limite de computadores) na mesma rede local:

- **Área de transferência (Clipboard) multi-PC:** tudo que for copiado (`Ctrl+C`) em **qualquer** computador (Host ou Cliente) — texto, imagem, arquivo ou pasta — é sincronizado automaticamente com o Host e todos os outros Clientes conectados.
- **Ouvir o alto-falante dos Clientes (Áudio):** o **Host** recebe e reproduz em tempo real o som que está tocando nos alto-falantes dos **Clientes** (captura via WASAPI Loopback).

## Estrutura do projeto

- `main.py` — Ponto de entrada (`Host` ou `Cliente`).
- `syncs/clipboard_hub.py` — Sincronização hub-and-spoke do Clipboard entre Host e múltiplos Clientes.
- `syncs/clipboard_win.py` — Leitura e escrita nativa no Windows (`CF_UNICODETEXT`, `CF_DIB`, `CF_HDROP`).
- `syncs/audio_stream.py` — Streaming de áudio WASAPI loopback (`Clientes -> Host`).
- `syncs/protocol.py` — Protocolo binário TCP para textos, imagens e arquivos/pastas.
- `syncs/discovery.py` — Descoberta automática de Hosts na rede local via UDP.
- `tests/test_syncs.py` — Testes automatizados.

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

> **Firewall do Windows:** no computador **Host**, permita o acesso nas portas TCP `50505` (Clipboard), TCP `50507` (Áudio) e UDP `50506` (Descoberta).

## Testes

```bash
python -m unittest discover -s tests -v
```
