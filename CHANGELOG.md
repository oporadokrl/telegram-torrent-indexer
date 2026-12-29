# Changelog

Todas as mudanças notáveis deste projeto serão documentadas neste arquivo.

## Política de Versionamento

O projeto segue o padrão `vMAJOR.MINOR.PATCH` (ex.: `v0.0.1`):

- **1º dígito (`MAJOR`)**: releases com mudanças profundas ou grande quantidade de alterações.
- **2º dígito (`MINOR`)**: adição de novas funções.
- **3º dígito (`PATCH`)**: correções de bugs (*bugfixes*).

---

## [v0.4.0] - 2026-12-29

### Adicionado
- **Suporte a imagens de capa** (`config.py`, `database.py`, `bot.py`):
  - Novas colunas `cover_file_id` e `cover_path` na tabela `torrents` (com migração automática via `PRAGMA table_info` para bancos existentes) e configuração `COVERS_DIR` (padrão `data/covers`).
  - Comando `/capa <id>` (alias `/cover <id>`), funcionando tanto respondendo a uma foto quanto enviando a foto com a legenda `/capa <id>`.
  - Exibição automática da capa nos detalhes (`/info <id>` e botões `#ID`) e limpeza do arquivo de capa ao usar `/deletar <id>`.
- **Testes**: adicionado `test_attach_cover_and_display_with_photo` em `tests/test_bot_handlers.py`.

---

## [v0.3.0] - 2026-12-29

### Adicionado
- **Busca Fuzzy (tolerância a erros de digitação)** (`src/telegram_torrent_indexer/database.py`):
  - Adicionado fallback automático `_fuzzy_search` com `difflib.SequenceMatcher` quando a busca FTS5 retorna 0 resultados.
  - Comparação normalizada (sem acentos, *case-insensitive*) com pesos maiores para nome (`1.15`) e tags (`1.10`) em relação a comentários/arquivos (`0.95`).
- **Testes**: adicionado `test_fuzzy_search_fallback` em `tests/test_database.py`.

---

## [v0.2.0] - 2026-12-29

### Adicionado
- **Sistema de recomendação híbrido** (`src/telegram_torrent_indexer/recommender.py`):
  - Filtragem baseada em conteúdo com TF-IDF e similaridade do cosseno sobre tags, tokens do nome/comentário e extensões dos arquivos internos, com decaimento temporal por recência.
  - Filtragem colaborativa usando similaridade de Jaccard entre usuários que baixaram os mesmos torrents (`0.70 * conteúdo + 0.30 * colaborativo`).
  - Explicabilidade das recomendações (tags, termos, formato ou usuários similares) e fallback para torrents populares em *cold start*.
- **Histórico de downloads** (`src/telegram_torrent_indexer/database.py`):
  - Tabela `user_downloads` para registrar solicitações de `.torrent` e `magnet:?`.
  - Novos métodos `record_download`, `get_user_download_history`, `get_all_torrents`, `get_all_user_download_sets` e `get_popular_torrents`.
- **Novos comandos no bot** (`src/telegram_torrent_indexer/bot.py`):
  - `/recomendar` (aliases `/recs`, `/para_voce`) para listar recomendações personalizadas.
  - `/historico` (alias `/history`) para consultar os últimos downloads do usuário.
- **Testes**: adicionada suíte em `tests/test_recommender.py` cobrindo conteúdo, colaborativo, *cold start* e integração com os handlers.

---

## [v0.1.0] - 2026-12-29

### Adicionado
- **Parser Bencode e Metadados** (`bencode.py`, `torrent_parser.py`): decodificação em Python puro, cálculo exato do `info_hash` SHA-1 a partir dos bytes brutos de `info`, suporte a torrents simples/multi-arquivo e links `magnet:?` (hex e Base32).
- **Banco SQLite + FTS5** (`database.py`): persistência de torrents, deduplicação por `info_hash` com mesclagem de tags e busca full-text (`unicode61 remove_diacritics 2`) ordenada por `bm25`.
- **Bot de Telegram** (`bot.py`, `config.py`):
  - Indexação automática de arquivos `.torrent` (com `#tags` na legenda) e links `magnet:?`.
  - Comandos `/start`, `/help`, `/buscar`, `/recentes`, `/info`, `/tag`, `/deletar`, `/stats` e `/importar`.
  - Paginação interativa, exibição de magnet, reenvio de `.torrent`, lista de arquivos internos e modo inline (`@bot <termo>`).
- **Documentação e Testes**: `README.md`, `QUICKSTART.md`, `.env.example` e suíte inicial de testes com `pytest`.
