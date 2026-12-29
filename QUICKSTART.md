# Quickstart Guide — Telegram Torrent Indexer

Coloque o bot para funcionar em menos de 5 minutos.

## 1. Pré-requisitos

- **Python 3.13+**
- **[uv](https://docs.astral.sh/uv/)** instalado
- Uma conta no Telegram

---

## 2. Criar o bot no Telegram

1. Abra o [@BotFather](https://t.me/BotFather) no Telegram.
2. Envie `/newbot` e siga as instruções para escolher o nome e o `@username` do bot.
3. Copie o **token** gerado (ex.: `123456789:ABCdef...`).
4. *(Opcional)* Para usar a busca em qualquer conversa digitando `@seu_bot termo`, envie `/setinline` ao `@BotFather`, selecione seu bot e defina um texto de dica (ex.: `Buscar torrent...`).

---

## 3. Configurar o projeto

Entre na pasta do projeto e crie o arquivo `.env`:

```bash
cd /home/yato/Work/telegram-torrent-indexer
cp .env.example .env
```

Edite o arquivo `.env` e preencha pelo menos o `BOT_TOKEN`:

```env
BOT_TOKEN=123456789:seu_token_aqui
DB_PATH=data/torrents.db
TORRENTS_DIR=data/torrents
ADMIN_IDS=
ALLOWED_CHAT_IDS=
PAGE_SIZE=5
MAX_TORRENT_SIZE_MB=20
```

> **Dica:** para descobrir seu ID numérico do Telegram (para preencher `ADMIN_IDS`), você pode usar um bot como `@userinfobot`.

---

## 4. Instalar dependências e iniciar

```bash
uv sync
uv run telegram-torrent-indexer
```

Se tudo estiver certo, o bot iniciará em modo polling e registrará automaticamente o menu de comandos `/` no Telegram.

---

## 5. Primeiros passos no Telegram

1. Abra a conversa com o seu bot e envie `/start`.
2. **Indexar um `.torrent`**: envie qualquer arquivo `.torrent` para o chat. Você pode colocar hashtags na legenda (ex.: `#linux #iso`) para já salvá-lo com tags.
3. **Indexar um magnet**: cole um link `magnet:?xt=urn:btih:...` no chat.
4. **Buscar**: digite `/buscar linux` (ou simplesmente `linux` no chat privado).
5. **Interagir com os resultados**:
   - Clique em `#ID` para abrir os detalhes.
   - Use **🧲 Magnet**, **📥 Baixar .torrent** ou **📁 Arquivos** para ver o conteúdo interno.
6. **Importar acervo local** *(opcional)*: se você já tiver arquivos `.torrent` no servidor, envie `/importar /caminho/da/pasta`.

---

## 6. Verificar os testes

Para confirmar que o parser, o banco FTS5 e os handlers estão funcionando:

```bash
uv run pytest -v
```
