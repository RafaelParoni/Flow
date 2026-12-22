# Syncs — Copiar e Colar na Rede Local

Programa base em Python (sem interface gráfica, usando apenas a biblioteca padrão do Python no Windows) para compartilhar **textos, arquivos e pastas** entre dois computadores na mesma rede usando `Ctrl+C` e `Ctrl+V`.

## Como funciona

1. Os dois computadores executam `sync_clipboard.py`.
2. Eles se encontram automaticamente na rede local via UDP (porta `50506`) ou você pode informar o IP do outro PC manualmente com `--peer`.
3. Quando você copia (`Ctrl+C`) um texto, arquivo ou pasta no **PC 1**:
   - O programa detecta a alteração na área de transferência.
   - Envia o texto ou faz streaming dos arquivos via TCP (porta `50505`) para o **PC 2**.
   - O **PC 2** salva os arquivos recebidos em `%TEMP%\Syncs_Clipboard\` e atualiza a área de transferência local (`CF_UNICODETEXT` ou `CF_HDROP`).
   - Ao apertar `Ctrl+V` no **PC 2**, ele cola exatamente o que foi copiado no **PC 1**.
4. O mesmo vale no sentido contrário (**PC 2** -> **PC 1**), com proteção contra loop para não reenviar o que acabou de receber.

## Como usar

Não precisa instalar nenhuma biblioteca externa (`pip`). Basta ter Python 3 no Windows.

### Modo automático (mesma rede Wi-Fi / cabo)

Nos dois computadores, execute:

```bash
python sync_clipboard.py
```

### Modo manual (informando o IP)

Se a descoberta automática não encontrar o outro PC (por exemplo, bloqueio de broadcast UDP no roteador), veja o IP exibido ao iniciar o programa e passe no `--peer`:

No **PC 1** (supondo que o IP do PC 2 seja `192.168.1.50`):
```bash
python sync_clipboard.py --peer 192.168.1.50
```

No **PC 2** (supondo que o IP do PC 1 seja `192.168.1.40`):
```bash
python sync_clipboard.py --peer 192.168.1.40
```

> **Firewall do Windows:** na primeira execução, permita o acesso na rede privada quando o Windows solicitar, ou libere as portas TCP `50505` e UDP `50506`.

## Arquivos do projeto

- `sync_clipboard.py` — Script principal (monitoramento da área de transferência + servidor/cliente TCP).
- `clipboard_win.py` — Leitura e escrita nativa na área de transferência do Windows (`CF_UNICODETEXT` e `CF_HDROP` via `ctypes`).
- `protocol.py` — Protocolo binário com streaming de arquivos/pastas em blocos de 64 KB.
- `discovery.py` — Descoberta automática de peers na rede local via broadcast UDP.
- `test_sync.py` — Testes automatizados (`python -m unittest test_sync.py -v`).
