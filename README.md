# Telegram Torrent Indexer Bot

Bot de Telegram em Python para indexação, organização por tags, busca full-text (SQLite FTS5) e distribuição de arquivos `.torrent` e links `magnet:?`.

> Novo por aqui? Veja o [Guia Rápido (Quickstart)](./QUICKSTART.md) para colocar o bot no ar em poucos minutos.

---

## Screenshots

| Indexação e Capa (`/capa`) | Busca com Fallback Fuzzy (`/buscar`) |
|---|---|
| ![Indexação e Capa](./docs/screenshots/01-indexacao-e-capa.png) | ![Busca Fuzzy](./docs/screenshots/02-busca-fuzzy.png) |

| Recomendações Personalizadas (`/recomendar`) |
|---|
| ![Recomendações](./docs/screenshots/03-recomendacoes.png) |

---

## Como funciona

O bot combina um **parser Bencode em Python puro**, um **índice SQLite com FTS5** e a biblioteca **`python-telegram-bot` (v22+ assíncrona)**:

1. **Recebimento e Parsing**:
   - Quando você envia um arquivo `.torrent` (no privado, grupo ou canal onde o bot está), o handler `handle_torrent_document` valida a extensão/MIME (`application/x-bittorrent`) e o limite de tamanho (`MAX_TORRENT_SIZE_MB`), baixa os bytes e chama `parse_torrent_bytes`.
   - O módulo `bencode.py` decodifica o arquivo e extrai a fatia exata em bytes da chave `info` (`extract_info_raw`), calculando o `info_hash` SHA-1 fiel à especificação BitTorrent.
   - São extraídos: nome (`name.utf-8` ou `name`), tamanho total, lista completa de arquivos internos, trackers (`announce` e `announce-list`), comentário, criador, data de criação, flag `private` e o link `magnet:?xt=urn:btih:...`.
   - Hashtags enviadas na legenda do arquivo (ex.: `#linux #iso`) são capturadas automaticamente como tags.
   - Links `magnet:?xt=urn:btih:...` (hexadecimal de 40 caracteres ou Base32 de 32 caracteres) colados no chat também são reconhecidos e indexados via `parse_magnet_link`.

2. **Armazenamento e Deduplicação**:
   - O arquivo `.torrent` original é salvo em `TORRENTS_DIR/<info_hash>.torrent`.
   - Os metadados e o `telegram_file_id` são gravados no SQLite (`DB_PATH`) pelo `TorrentDatabase.upsert_torrent`.
   - Se o `info_hash` já existir no banco, o bot **não duplica** o registro: ele atualiza metadados faltantes e mescla as novas tags com as existentes.

3. **Busca Full-Text (SQLite FTS5) + Fallback Fuzzy**:
   - A tabela virtual `torrents_fts` é mantida sincronizada automaticamente por triggers (`INSERT`, `UPDATE`, `DELETE`) usando o tokenizador `unicode61 remove_diacritics 2`.
   - Isso permite buscar por **nome**, **caminhos dos arquivos internos**, **comentário** e **tags**, ignorando acentos (ex.: `colecao` encontra `Coleção`) e aceitando prefixos (ex.: `ubunt` encontra `Ubuntu`).
   - Os resultados são ordenados por relevância (`bm25`) com pesos maiores para nome (`10.0`) e tags (`5.0`).
   - Quando o FTS5 não encontra resultados (por exemplo, por erro de digitação como `ubnutu desktpo` ou `blnder`), entra automaticamente o **fallback fuzzy** (`_fuzzy_search` com `difflib.SequenceMatcher`), comparando tokens normalizados com pesos maiores para nome e tags.

4. **Navegação Interativa e Modo Inline**:
   - As listas de busca e `/recentes` exibem botões `#ID` e navegação `⬅️ Anterior` / `Próxima ➡️`.
   - Para respeitar o limite de 64 bytes do `callback_data` no Telegram, o termo de busca fica em um cache em memória (`OrderedDict`) identificado por um hash curto de 4 bytes.
   - Nos detalhes de um torrent, os botões permitem copiar o **Magnet**, baixar novamente o **`.torrent`** (via `telegram_file_id` ou arquivo local) ou navegar pela **lista de arquivos internos** paginada.
   - No modo inline (`@seu_bot <termo>`), é possível pesquisar e enviar cartões com magnet em qualquer conversa.

5. **Sistema de Recomendação Híbrido** (`recommender.py`):
   - Sempre que um usuário baixa um `.torrent` ou solicita o link `magnet:?`, a ação é registrada na tabela `user_downloads`.
   - O comando `/recomendar` combina **filtragem baseada em conteúdo (TF-IDF + similaridade do cosseno)** sobre tags, tokens do nome/comentário e extensões dos arquivos internos (com decaimento temporal dando mais peso aos downloads recentes) e **filtragem colaborativa** via similaridade de Jaccard entre usuários que baixaram os mesmos torrents (`0.70 * conteúdo + 0.30 * colaborativo`).
   - Cada recomendação explica o motivo (ex.: `tags: #linux, #iso | formato: .iso | usuários similares também baixaram`). Para usuários sem histórico, há fallback para os itens mais populares do índice.

---

## Arquitetura do Projeto

```text
telegram-torrent-indexer/
├── .env.example
├── pyproject.toml
├── QUICKSTART.md
├── README.md
├── src/telegram_torrent_indexer/
│   ├── __init__.py         # Ponto de entrada (main) e polling
│   ├── config.py           # Carregamento de configurações via .env
│   ├── bencode.py          # Encoder/decoder Bencode e extract_info_raw
│   ├── torrent_parser.py   # Parsing de .torrent, magnet:? e formatação de tamanhos
│   ├── database.py         # Persistência SQLite + FTS5 (triggers, busca, stats)
│   ├── recommender.py      # Motor de recomendação híbrido (TF-IDF + Jaccard)
│   └── bot.py              # Handlers de comandos, documentos, callbacks e inline
└── tests/
    ├── test_bencode_and_parser.py
    ├── test_database.py
    └── test_bot_handlers.py
```

---

## Variáveis de Ambiente

Copie `.env.example` para `.env` e ajuste conforme necessário:

| Variável | Padrão | Descrição |
|---|---|---|
| `BOT_TOKEN` | *(obrigatório)* | Token do bot gerado pelo `@BotFather` |
| `DB_PATH` | `data/torrents.db` | Caminho do banco SQLite |
| `TORRENTS_DIR` | `data/torrents` | Pasta onde os arquivos `.torrent` são salvos |
| `COVERS_DIR` | `data/covers` | Pasta onde as imagens de capa são salvas |
| `ADMIN_IDS` | *(vazio)* | IDs numéricos de usuários administradores separados por vírgula |
| `ALLOWED_CHAT_IDS` | *(vazio)* | IDs de chats/grupos/canais permitidos separados por vírgula (vazio = todos) |
| `PAGE_SIZE` | `5` | Quantidade de resultados por página (1 a 10) |
| `MAX_TORRENT_SIZE_MB` | `20` | Tamanho máximo aceito para upload de `.torrent` em MB |

> **Observação sobre permissões:** quando `ADMIN_IDS` está vazio, qualquer usuário pode usar `/tag` e `/deletar` nos torrents. Quando `ADMIN_IDS` está preenchido, apenas administradores ou o usuário que indexou o torrent podem editá-lo/removê-lo, e `/importar` fica restrito aos administradores.

---

## Comandos Disponíveis

| Comando | Descrição |
|---|---|
| `/start`, `/help` | Exibe a mensagem de boas-vindas e a lista de comandos |
| `/buscar <termo>` | Busca torrents no índice (aliases: `/search`, `/b`). No chat privado, enviar texto sem `/` também faz busca |
| `/recentes` | Lista os últimos torrents indexados (alias: `/recent`) |
| `/recomendar` | Recomendações personalizadas baseadas no seu histórico (aliases: `/recs`, `/para_voce`) |
| `/historico` | Lista seus últimos torrents baixados (alias: `/history`) |
| `/info <id>` | Mostra detalhes completos de um torrent pelo ID (com capa, se cadastrada) |
| `/capa <id>` | Define imagem de capa (responda a uma foto ou envie foto com legenda `/capa <id>`) |
| `/tag <id> <tags>` | Adiciona uma ou mais tags ao torrent (ex.: `/tag 12 linux iso`) |
| `/deletar <id>` | Remove o torrent do banco e apaga o `.torrent` local (alias: `/delete`) |
| `/stats` | Exibe total de torrents, arquivos e tamanho total indexado |
| `/importar <pasta>` | Importa recursivamente todos os `*.torrent` de uma pasta local (alias: `/import`) |

---

## Execução e Testes

```bash
# Instalar dependências
uv sync

# Iniciar o bot
uv run telegram-torrent-indexer

# Rodar a suíte de testes
uv run pytest -v
```

---

## Versionamento e Releases

O projeto utiliza versionamento no formato `vMAJOR.MINOR.PATCH` (baseado em `v0.0.1`):

| Dígito | Significado | Quando incrementar | Exemplo |
|---|---|---|---|
| **1º (`MAJOR`)** | Mudanças profundas | Refatorações grandes, mudanças incompatíveis ou grande volume de alterações | `v0.2.0` → `v1.0.0` |
| **2º (`MINOR`)** | Novas funções | Adição de novos comandos, algoritmos ou integrações sem quebrar o existente | `v0.2.0` → `v0.3.0` |
| **3º (`PATCH`)** | Bugfix | Correções de erros, ajustes de texto ou pequenas melhorias internas | `v0.2.0` → `v0.2.1` |

### Fluxo para publicar uma nova versão

1. Atualize o campo `version` em `pyproject.toml` (sem o prefixo `v`, ex.: `"0.2.1"`).
2. Registre as alterações em [CHANGELOG.md](./CHANGELOG.md) sob `## [vX.Y.Z] - AAAA-MM-DD`.
3. Execute a suíte de testes (`uv run pytest -v`) para validar a release.
4. Crie o commit e a tag Git correspondente:
   ```bash
   git add pyproject.toml CHANGELOG.md
   git commit -m "chore: release vX.Y.Z"
   git tag -a vX.Y.Z -m "Release vX.Y.Z"
   ```

Consulte o histórico completo de versões em [CHANGELOG.md](./CHANGELOG.md).

---

## Licença

Este projeto é distribuído sob a licença **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. Veja o arquivo [LICENSE](./LICENSE) para o texto completo.
