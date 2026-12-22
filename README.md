# Syncs — Copiar e Colar na Rede Local

Programa base em Python (sem interface gráfica, usando apenas a biblioteca padrão do Python no Windows) para compartilhar **textos, imagens, arquivos e pastas** entre dois computadores na mesma rede usando `Ctrl+C` e `Ctrl+V`.

## Como funciona

1. Os dois computadores executam `sync_clipboard.py`.
2. Ao iniciar, o programa mostra o IP deste computador e exibe a **lista de computadores encontrados na rede** (descoberta automática via UDP na porta `50506`).
3. No **PC 1**, você seleciona o número da lista ou digita o IP do **PC 2**; no **PC 2**, você seleciona ou digita o IP do **PC 1**.
4. Quando você copia (`Ctrl+C`) um texto, imagem (`PrintScreen`/`Win+Shift+S`/navegador), arquivo ou pasta no **PC 1**:
   - O programa detecta a alteração na área de transferência.
   - Envia os dados via TCP (porta `50505`) para o **PC 2**.
   - O **PC 2** atualiza a área de transferência local (salvando arquivos recebidos em `%TEMP%\Syncs_Clipboard\`).
   - Ao apertar `Ctrl+V` no **PC 2**, ele cola exatamente o que foi copiado no **PC 1**.
5. O mesmo vale no sentido contrário (**PC 2** -> **PC 1**), com proteção contra loop para não reenviar o que acabou de receber.

## Como usar

Não precisa instalar nenhuma biblioteca externa (`pip`). Basta ter Python 3 no Windows.

### Modo interativo (padrão)

Nos dois computadores, execute:

```bash
python sync_clipboard.py
```

Depois escolha o outro computador na lista exibida ou digite o IP dele (pressione `Enter` para atualizar a lista).

### Modo direto via linha de comando (`--peer`)

Se preferir já iniciar conectado sem passar pelo menu:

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
