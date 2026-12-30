# LifeLog MCP

**LifeLog MCP** — backend персонального LifeLog, подключающий долговременную память, структурированный финансовый учёт и уведомления к AI через **Model Context Protocol (MCP)**.

Проект предоставляет MCP-сервер на Python/FastMCP, хранит данные в PostgreSQL и использует Telegram как канал идентификации и доставки уведомлений. Архитектура построена так, чтобы AI отвечал за понимание естественного языка и выбор подходящего инструмента, а сервер — за валидацию, изоляцию данных, транзакционность и детерминированные операции с PostgreSQL.

**[LifeLog Mail Engine](docs/mail.md)** подключает несколько ящиков Яндекс.Почты для чтения и мониторинга. После установки миграции и настройки ключа запустите на сервере `.venv/bin/python -m scripts.mail_account`. Пароли приложений вводятся только в терминале. Инструкции по поиску, файлам, уведомлениям, PM2 и откату приведены в руководстве.

> Ветка \`main\` отражает текущее состояние проекта. Папки \`app/domains/*\` присутствуют как архитектурные заделы, но в текущей версии полноценная прикладная реализация сосредоточена прежде всего в памяти, финансах, идентификации и уведомлениях.

---

## Что такое LifeLog

LifeLog — персональная система накопления жизненных данных, в которой ChatGPT может выступать естественным интерфейсом к собственной базе пользователя.

Примеры сценариев:

- «Запомни, что я решил…»
- «Запиши расходы: бензин 2000 ₽».
- «Сколько я потратил на табак за месяц?»
- «Покажи расходы по категориям».
- «Сколько было расходов в конкретном магазине?»

Главный принцип разделения ответственности:

**AI понимает запрос → MCP-инструмент структурирует операцию → сервис выполняет бизнес-логику → PostgreSQL хранит данные → Outbox/Dispatcher доставляет уведомление.**

---

## Архитектура

\`\`\`text
                         ┌──────────────────────┐
                         │       ChatGPT        │
                         │ natural language +   │
                         │ tool selection       │
                         └──────────┬───────────┘
                                    │ MCP
                                    ▼
                         ┌──────────────────────┐
                         │    LifeLog MCP       │
                         │       FastMCP         │
                         └──────────┬───────────┘
                                    │
                ┌───────────────────┼───────────────────┐
                │                   │                   │
                ▼                   ▼                   ▼
        ┌──────────────┐    ┌──────────────┐    ┌───────────────┐
        │    Memory    │    │   Finance    │    │    System     │
        │   service    │    │   services   │    │     tools     │
        └──────┬───────┘    └──────┬───────┘    └───────────────┘
               │                   │
               └──────────┬────────┘
                          ▼
                   ┌─────────────┐
                   │ PostgreSQL  │
                   │             │
                   │ users       │
                   │ memories    │
                   │ finance_*   │
                   │ oauth_*     │
                   │ outbox      │
                   └──────┬──────┘
                          │
                          ▼
                 ┌──────────────────┐
                 │ Notification     │
                 │ Outbox           │
                 └────────┬─────────┘
                          ▼
                 ┌──────────────────┐
                 │ Notification     │
                 │ Dispatcher       │
                 └────────┬─────────┘
                          ▼
                    Telegram Bot API
\`\`\`

---

# Основные возможности

## 1. Долговременная память

LifeLog хранит записи памяти в таблице \`memories\`.

Каждая запись содержит владельца, UUID, текст, тип памяти и временные метки.

Семантика времени памяти:

- `occurred_at` — когда произошёл описанный факт или событие; он задаётся
  явно и может быть неизвестен (`null`);
- `created_at` — когда LifeLog сохранил запись;
- `updated_at` — когда LifeLog последний раз изменил запись.

`created_at` никогда не используется вместо неизвестного `occurred_at`.

### MCP-инструменты

**\`remember\`**

Высокоуровневый инструмент для сохранения обычных воспоминаний:

- факты;
- события;
- мысли;
- идеи;
- наблюдения.

Финансовые операции через \`remember\` не сохраняются: для них используется отдельный финансовый инструмент.

**\`create_memory\`**

Низкоуровневый инструмент создания записи памяти.

**\`update_memory\` / \`delete_memory\`**

Изменение и удаление memory по идентификатору владельца запроса.

Оба инструмента проходят через \`MemoryService\`, который отвечает за транзакцию, ownership и создание события уведомления.

**\`get_memory\`**

Возвращает одну принадлежащую пользователю запись по ID. Текст ответа ограничен
8 000 символами; при усечении возвращается признак `text_truncated`.

**\`search_memories\`**

Ищет принадлежащие пользователю воспоминания по естественно сформулированному
тексту с PostgreSQL Full-Text Search и ранжирует их по релевантности. Поддерживает
фильтр `memory_type`, диапазон `occurred_from`/`occurred_to` и лимит от 1 до 50.
Пустой запрос и диапазон с обратными границами отклоняются. В списочной выдаче
текст каждой записи ограничен 2 000 символами.

**\`memory_timeline\`**

Возвращает хронологическую выборку за заданный период по `occurred_at`; хотя бы
одна граница периода обязательна. Записи без известной даты события в таймлайн
не включаются.

**\`semantic_search_memories\`**

Отдельный от FTS поиск по cosine similarity OpenAI embeddings. Поддерживает те
же фильтры `memory_type`, `occurred_from`/`occurred_to`, лимит от 1 до 50 и
дополнительный порог `min_similarity` от -1 до 1. Результат содержит
`memory_id`, текст, даты и similarity score. Поиск всегда ограничен владельцем
запроса. `search_memories` продолжает быть независимым PostgreSQL FTS-поиском.

### Semantic embeddings setup

Semantic search requires PostgreSQL with the [pgvector](https://github.com/pgvector/pgvector)
extension available and an OpenAI API key in the untracked `.env` file:

```dotenv
OPENAI_API_KEY=...
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
OPENAI_EMBEDDING_DIMENSIONS=1536
```

The configured model and dimensions are stored with every vector. This permits
a later switch to `text-embedding-3-large` without overwriting historical model
vectors. The migration enables an available `vector` extension and stops before
changing the schema if the PostgreSQL server does not provide pgvector. It never
deletes memories.

After applying the Alembic migration, backfill existing memories explicitly;
it never runs during MCP startup:

```bash
.venv/bin/python -m scripts.backfill_memory_embeddings --batch-size 100
```

The command is idempotent: it skips vectors whose model, dimensions, and
SHA-256 content hash already match. It prints aggregate progress only. Re-run it
after a temporary OpenAI failure, after adding the API key, or after changing a
model/dimension setting. New and text-updated memories attempt a bounded,
best-effort embedding refresh after the memory transaction has committed; a
failed OpenAI request never loses the memory and is recoverable by backfill.

OpenAI bills embedding requests by input tokens. Consult the current OpenAI
pricing page before a large backfill; no API call is made by the test suite.
The current implementation performs exact pgvector cosine search and does not
create an HNSW or IVFFlat index. Add one only after measuring a larger corpus.

Run semantic-memory tests with:

```bash
.venv/bin/python -m pytest -q tests/test_embedding_service.py tests/test_memory_embeddings.py
```

---

## 2. Финансовый учёт

Финансовая подсистема разделяет операцию и её позиции:

\`\`\`text
FinanceEvent
    │
    └── FinanceItem[]
\`\`\`

### FinanceEvent

Содержит:

- тип операции: \`expense\` или \`income\`;
- место операции;
- валюту;
- общую сумму;
- владельца;
- UUID;
- временные метки.

### FinanceItem

Каждая позиция содержит название, категорию, количество, единицу измерения и стоимость.

### Категории

Текущий enum категорий:

\`\`\`text
dairy
meat
vegetables
fruits
grocery
drinks
alcohol
tobacco
household
medicine
transport
online_payments
home
salary
part_time
gift
other
taxi_income
taxi_commission
taxi_tax
taxi_fuel
\`\`\`

Для доходов водителя от заказов такси указывайте `taxi_income` и тип операции
`income`, в том числе в `query_finance`. Расходы (`expense`) включают пополнение
баланса агрегатора (`taxi_commission`), фактическую оплату НПД (`taxi_tax`)
и топливо для работы в такси (`taxi_fuel`). Комиссия и налог автоматически
не рассчитываются. Поездки пассажира и личные заправки остаются в `transport`.

Натуральное описание запроса преобразуется AI в строго типизированную финансовую структуру. Сервер не вызывает LLM внутри финансового запроса.

### MCP-инструмент

**\`create_finance_event\`**

Используется для покупок, расходов, оплаты услуг, доходов, зарплаты, подработки, продаж и других финансовых операций.

Инструмент принимает структурированную Pydantic-модель \`FinanceEventCreate\`.

**\`update_finance_event\`**

Изменяет метаданные финансового события: тип операции, место или валюту.

**\`update_finance_item\` / \`delete_finance_item\`**

Изменяют или удаляют отдельную позицию \`FinanceItem\` внутри события. После
каждой операции \`total_amount\` события пересчитывается по оставшимся позициям
в одной транзакции. Удаление последней позиции запрещено — для этого нужно
удалить всё событие через \`delete_finance_event\`.

**\`delete_finance_event\`**

Удаляет финансовое событие вместе со всеми его позициями.

---

# 3. Финансовая аналитика

**\`query_finance\`** — детерминированный MCP-инструмент чтения финансовых данных из PostgreSQL.

Поддерживаемые режимы:

\`\`\`text
total_amount
transactions
group_by_category
group_by_place
statistics
summary
\`\`\`

### Фильтры

- категория;
- тип операции;
- название товара;
- место;
- дата от;
- дата до.

В режиме \`transactions\` каждая позиция также возвращает \`event_id\` и \`item_id\`,
чтобы ChatGPT мог адресно исправить или удалить нужную запись.

### Сортировка

\`\`\`text
date
amount
title
place
category
count
\`\`\`

Направления:

\`\`\`text
asc
desc
\`\`\`

Лимит результата: от 1 до 100.

\`query_finance\` не интерпретирует естественный язык. Он получает нормализованные аргументы и выполняет детерминированные SQLAlchemy-запросы через \`FinanceQueryService\` и \`FinanceRepository\`.

\`\`\`text
Natural language
       ↓
ChatGPT
       ↓
structured MCP arguments
       ↓
FinanceQueryService
       ↓
FinanceRepository
       ↓
PostgreSQL
\`\`\`

---

# 4. Multi-user ownership

LifeLog содержит модели \`users\` и \`user_identities\`.

Каждая память и каждая финансовая операция принадлежат конкретному пользователю через \`user_id\`.

Изоляция реализована на серверной стороне:

- другой пользователь не может получить чужую memory;
- финансовые запросы ограничиваются владельцем;
- агрегаты и статистика строятся только по данным текущего пользователя.

Это дополнительно покрывается тестами в \`tests/test_user_scoping.py\`.

---

# 5. OAuth и вход через Telegram

Для многопользовательского режима реализован OAuth authorization server adapter поверх FastMCP.

Поддерживаются:

- динамическая регистрация OAuth-клиентов;
- authorization requests;
- одноразовые authorization codes;
- refresh tokens;
- JWT access tokens;
- token revocation;
- хранение состояния OAuth в PostgreSQL.

### Telegram OIDC

Telegram используется как identity provider.

Поток:

\`\`\`text
MCP Client
   ↓
LifeLog OAuth
   ↓
Telegram OIDC
   ↓
ID Token validation
   ↓
Telegram user ID
   ↓
User / UserIdentity
   ↓
Authorization Code
   ↓
Access + Refresh Token
\`\`\`

Предусмотрены:

- PKCE;
- state;
- nonce;
- проверка подписи ID token;
- issuer;
- audience;
- lifetime;
- nonce;
- token version для отзыва JWT.

Client secret, полученный через Dynamic Client Registration, шифруется перед сохранением в PostgreSQL.

---

## 6. Personal Telegram account

LifeLog supports a **user's personal Telegram account** through the Telegram User API (MTProto), implemented with Telethon. This is separate from both Telegram OIDC authentication and the Telegram Bot API used for notifications.

### What this enables

The connected personal account can:

- search Telegram contacts by phone, username, Telegram ID, or name;
- explicitly allowlist contacts, including contacts without a username;
- read message history from an allowlisted peer;
- retrieve new inbound messages from active monitored dialogues;
- send messages only after explicit confirmation.

### Security model

The personal Telegram session is encrypted at rest. Access is scoped to the current LifeLog user and to an explicit peer allowlist.

Sending is deliberately two-step:

```text
telegram_send_message
        ↓
prepared encrypted draft
        ↓
confirmation card
        ↓
telegram_confirm_send
        ↓
Telegram User API
```

The confirmation card shows the exact recipient and exact message and provides **Send** / **Cancel** actions. Pending drafts expire and cannot be reused after cancellation, expiration, or successful delivery.

### Contact discovery

`telegram_search_contacts` resolves contacts and returns a stable `telegram_peer_id`. This means a contact does not need a public `@username` to be added safely.

Typical flow:

```text
telegram_search_contacts
        ↓
telegram_add_allowed_contact
        ↓
telegram_get_messages / telegram_start_monitoring / telegram_send_message
```

### Reading and monitoring

`telegram_get_messages` is an explicit history read for one allowlisted peer.

For more than 100 messages, use the same paging contract as MAX. Pick an enabled
entry from `telegram_list_allowed_contacts`. Example for the latest 250 messages
(replace the IDs with those from the same entry):

```text
telegram_get_messages(allowed_peer_id=17, account_id=2, paginated=true, limit=100)
telegram_get_messages(allowed_peer_id=17, account_id=2, cursor="<first next_cursor>", limit=100)
telegram_get_messages(allowed_peer_id=17, account_id=2, cursor="<second next_cursor>", limit=50)
```

Read the structured `result` object. Append `messages` in order (newest first).
Use the latest `next_cursor` while `has_more` is true and the target count has
not been reached. Use `count` for the actual number returned. The page size is
capped at 100 and by `TELEGRAM_MAX_MESSAGES_PER_REQUEST`. Reduce it for long
messages. `oldest_ms` and `newest_ms` are null on empty pages.

Optional `since_ms` (inclusive) and `until_ms` (exclusive) are Unix milliseconds.
A date bound or cursor enables paging automatically. Cursors retain the range
and belong to one user, account and allowed peer. Do not mix paging with
`after_message_id`. Without paging parameters the original list format remains.
History reads do not advance monitoring. Only history visible to the account
is available. Refresh the MCP tool list after deployment.

`telegram_get_new_messages` returns only new inbound messages from peers with active monitors and advances a per-dialogue watermark. It is a bounded polling operation, not an unrestricted scan of the Telegram account and not a push channel by itself.

Monitoring is controlled with:

- `telegram_start_monitoring`
- `telegram_stop_monitoring`

### Authentication

`telegram_connect` supports staged phone/code authorization and official QR login. QR login keeps the live Telethon QR runtime in process memory; reusable QR tokens are not persisted in PostgreSQL. The authorized MTProto session is encrypted before it is stored.

### Multiple accounts

Use `telegram_list_accounts` to find your account IDs and `telegram_rename_account` to change a label. Select the sending account by `account_id`.


# 7. Telegram Notifications

Telegram как канал уведомлений отделён от Telegram OIDC.

**Telegram OIDC** — идентификация.

**Telegram Bot API** — доставка сообщений.

Подписка пользователя хранится в:

\`\`\`text
telegram_notification_subscriptions
\`\`\`

Система построена на **Transactional Outbox Pattern**.

При создании memory или finance event в той же транзакции создаётся запись в:

\`\`\`text
notification_outbox
\`\`\`

Outbox хранит агрегат, тип события, владельца, безопасный payload, статус, количество попыток, время следующей попытки и информацию об ошибке.

---

## 7. Telegram Personal Account Integration

LifeLog MCP поддерживает работу с **личным аккаунтом Telegram через MTProto (Telethon)**. Это отдельная подсистема от Telegram OIDC и Telegram Bot API: OIDC используется для входа пользователя в LifeLog, Bot API — для системных уведомлений, а Telegram User API предоставляет AI ограниченный доступ к личным Telegram-диалогам пользователя.

### Что реализовано

- подключение личного Telegram-аккаунта;
- авторизация по телефону/коду и через официальный QR-login Telethon;
- поддержка Telegram 2FA;
- зашифрованное хранение Telethon `StringSession` в PostgreSQL;
- универсальный поиск контактов по номеру телефона, имени, `@username` и Telegram ID;
- явный per-user allowlist разрешённых диалогов;
- чтение истории конкретного разрешённого диалога;
- получение новых входящих сообщений только из активных разрешённых мониторов;
- управляемое включение и остановка мониторинга диалога;
- двухшаговая отправка сообщений с обязательным подтверждением;
- интерактивная MCP Apps-карточка с точным получателем и текстом перед отправкой;
- отмена подготовленного сообщения без вызова Telegram API;
- короткоживущие зашифрованные черновики исходящих сообщений.

### Безопасностная модель

Телеграм-подсистема следует принципу **explicit allowlist**: наличие контакта в Telegram само по себе не означает, что AI может читать или писать этот диалог. Для работы с диалогом он должен быть явно добавлен пользователем в allowlist.

Идентичность peer определяется стабильной парой `peer_type + telegram_peer_id`, а пользовательский `TelegramAccount` привязан к конкретному `user_id`. Данные разных пользователей не смешиваются.

Telethon `StringSession` хранится только в зашифрованном виде. QR runtime-объекты и живые Telethon clients не сериализуются в PostgreSQL. Текст подготовленного исходящего сообщения также хранится зашифрованным и очищается после отправки или отмены.

### Отправка сообщений

Отправка намеренно разделена на два этапа:

```text
telegram_send_message
        ↓
encrypted pending draft
        ↓
interactive confirmation card
     ┌──┴──┐
  Send   Cancel
    ↓       ↓
confirm   cancel
    ↓
Telegram MTProto
```

Прямой `telegram_send_message` не отправляет сообщение в Telegram. Он только создаёт короткоживущий pending request. Фактическая отправка происходит исключительно через `telegram_confirm_send` после явного подтверждения.

### MCP tools

```text
telegram_connect
telegram_status
telegram_list_accounts
telegram_rename_account
telegram_disconnect
telegram_search_contacts
telegram_add_allowed_contact
telegram_list_allowed_contacts
telegram_remove_allowed_contact
telegram_send_message
telegram_confirm_send
telegram_cancel_send
telegram_get_messages
telegram_get_new_messages
telegram_start_monitoring
telegram_stop_monitoring
```

`telegram_get_new_messages` является MCP-операцией получения новых сообщений из активных мониторов; сама по себе она не является push-каналом. Отдельный polling worker может обнаруживать новые входящие сообщения и создавать нейтральные Notification Outbox события без сохранения текста сообщения в outbox payload.

### Текущие границы

Один пользователь LifeLog может подключить несколько личных аккаунтов Telegram. У каждого аккаунта своя метка и свой список разрешённых диалогов.

---

## Вход по QR-коду в MAX и Telegram

LifeLog генерирует PNG в оперативной памяти через `qrcode` и Pillow. MCP-клиент получает готовый `ImageContent` с MIME-типом `image/png`. ChatGPT не нужно рисовать или перекодировать QR. Сервер не сохраняет PNG на диске, не создаёт публичную ссылку и не обращается к внешним генераторам.

### Как войти

1. Выберите один инструмент и запустите вход один раз. Для нового аккаунта укажите свободную метку.

   ```text
   max_connect(operation="qr_start", account_label="Личный")
   telegram_connect(operation="qr_start", account_label="Личный")
   ```

2. Отсканируйте изображение в соответствующем приложении и подтвердите вход. Не пересылайте код. Если используете телефон для сканирования, откройте изображение на другом доверенном экране.
3. Проверьте статус тем же инструментом с полученным `flow_id`. Повторный запрос возвращает актуальную картинку в рамках той же попытки, пока QR доступен.

   ```text
   max_connect(operation="qr_status", flow_id="…")
   telegram_connect(operation="qr_status", flow_id="…")
   ```

4. Дождитесь `connected`. При ответе Telegram `password_required` завершите вход в терминале по инструкции ниже. Для отмены используйте `operation="cancel"` с тем же `flow_id`. После `expired` или `failed` старую попытку продолжить нельзя.

Без метки можно создать первый аккаунт. Для повторного QR-входа укажите существующий `account_id` и используйте тот же аккаунт мессенджера. Новая метка создаёт отдельную запись. Сканирование другим аккаунтом при явном `account_id` завершается ошибкой `identity_changed`.

### Облачный пароль Telegram

Для статуса `password_required` нужна миграция Alembic `6a4f86cb91d2` или более поздняя. Она расширяет `telegram_auth_flows.status` до 32 символов. После сканирования LifeLog сохраняет зашифрованную промежуточную сессию и отключает QR-клиент.

В доверенном интерактивном терминале на сервере LifeLog из корня проекта выполните команду. Замените `1` внутренним ID владельца в LifeLog, а `UUID` — значением `flow_id` текущего входа.

```bash
.venv/bin/python -m scripts.telegram_2fa --user-id 1 --flow-id UUID
```

Введите облачный пароль только в скрытом приглашении `getpass`. Не отправляйте его в чат и не добавляйте в команду. Скрипт проверяет владельца и срок входа, вызывает `submit_2fa` напрямую и выводит `connected` и номер аккаунта. Для проверки вызовите `telegram_connect(operation="qr_status", flow_id="…")`.

После неверного пароля повторите команду с тем же `flow_id`. Срок входа отсчитывается от старта (по умолчанию 600 секунд). После пяти неудачных попыток или истечения срока начните новый `qr_start` с той же меткой. Если сканирование завершилось ошибкой до обновления базы, для входа нужен новый QR.

### Если клиент не показывает PNG

В клиенте с поддержкой [MCP Apps](https://developers.openai.com/plugins/build/chatgpt-ui) вызовите `auth_qr_preview(provider="max", flow_id="…")` или `auth_qr_preview(provider="telegram", flow_id="…")`. Резервная карточка проверяет владельца попытки и получает PNG в `_meta` результата. Она показывает оставшееся время и скрывает код после истечения срока. Карточка не отправляет изображение по сети. Для обновления повторите вызов с тем же `flow_id`.

Если клиент не показывает ни изображение, ни карточку, используйте доверенный MCP-клиент с поддержкой `ImageContent` под тем же пользователем LifeLog. Не копируйте ссылку в QR-сервисы. Для проверки конкретной версии ChatGPT, включая iOS, откройте тестовый вход, проверьте сканирование и повторный показ через `qr_status`. Поддержка конкретного интерфейса требует отдельной проверки на устройстве.

### Что получает MCP-клиент

- В `structuredContent` сохранены `flow_id`, `status`, `qr_url` и `expires_at`. Поле `expires_in_seconds` показывает оставшееся время в секундах с округлением вверх. Срок ограничен временем жизни QR у провайдера и общей длительностью попытки.
- `qr_url` оставлено для совместимости в структурированном ответе инструментов подключения. Поле содержит секрет входа. Не записывайте его, PNG или полный ответ MCP в логи. Текстовая часть ответа не дублирует ссылку.
- В Telegram после ротации токена `qr_status` возвращает новый QR. Пока токен обновляется или MAX завершает подтверждение, возможен `pending` без изображения. Повторите запрос статуса. Завершённые попытки не возвращают QR.
- Живые клиенты находятся в памяти процесса. Запросы одной попытки должны попадать в тот же процесс LifeLog. После его перезапуска незавершённый вход может потребоваться начать заново.
- Если вернулось `image_error="qr_render_failed"`, проверьте установку `qrcode[pil]` и запросите `qr_status` до истечения срока.

### Диагностика MAX

Для поиска сбоя в журнале MCP используйте `flow_id`. Запись `MAX QR authorization failed` показывает этап (`connect`, `request_qr`, `poll_qr`, `confirm_qr`, `login` или `persist`), код ошибки, класс исключения, функцию и номер строки, числовой код операции при наличии и признак вызова `on_start`. Текст исключения и ответ провайдера в эту запись не включаются. Подтверждение на телефоне само по себе не означает, что клиент получил профиль и сохранил сессию.

При ошибке разбора начального ответа PyMax ищите рядом запись `MAX login validation` с тем же `flow_id`. Она содержит код операции (`19` для `LOGIN`, `8` для `LOGIN2`), имя модели, число ошибок, до пяти обезличенных путей к полям и типы ошибок. Динамические ключи и индексы заменены на `*`.

- `filter_snapshot` означает, что клиент пропускает некорректные элементы начального списка чатов или контактов либо группу сообщений проблемного чата. Если сама коллекция имеет неверный тип, клиент пропускает её целиком. Это касается только данных в памяти при входе. История и список чатов запрашиваются отдельно.
- `reject` означает, что ошибка затрагивает другие поля, например профиль или параметры авторизации. Вход останавливается без замены сохранённой сессии.

---

## Личные аккаунты MAX Messenger

LifeLog подключает личные аккаунты через неофициальный клиент PyMax и QR-код. Для каждого аккаунта в PostgreSQL хранится отдельная зашифрованная сессия. Сохраните действующий ключ `MAX_SESSION_ENCRYPTION_KEY`. Для добавления второго аккаунта смена ключа, повторный вход в первый аккаунт и новая миграция не нужны.

### Подключение и переименование

1. Вызовите `max_list_accounts()`. В ответе `account_id` — постоянный идентификатор в LifeLog, `max_user_id` — идентификатор пользователя в MAX, `account_label` — ваша метка.
2. Для нового аккаунта вызовите `max_connect(operation="qr_start", account_label="Работа")`. Только при первом подключении можно опустить метку. Тогда аккаунт получит имя `legacy`.
3. Отсканируйте QR-код нужным аккаунтом MAX. Для проверки вызовите `max_connect(operation="qr_status", flow_id="…")` с полученным `flow_id`. При успехе сохраните `account_id`. Для отмены используйте `operation="cancel"` с тем же `flow_id`. QR для разных меток могут действовать одновременно.
4. Проверьте подключение через `max_status(account_id=2)`. Без параметров инструмент показывает общий статус. В примерах замените `2` на полученный ID.
5. Переименуйте аккаунт через `max_rename_account(account_id=2, account_label="Офис")`. Метка должна быть уникальна у текущего пользователя и содержать от 1 до 64 символов после удаления пробелов по краям. ID, сессия, чаты, мониторинг и черновики сохраняются.

Для повторного входа вызовите `max_connect(operation="qr_start", account_id=2)` и отсканируйте код тем же аккаунтом MAX. Один `max_user_id` может быть привязан только один раз. При ошибках исходные сессии сохраняются.

| Код | Что делать |
| --- | --- |
| `already_linked` | Аккаунт уже привязан. Проверьте `max_list_accounts()` и для повторного входа выберите свой существующий ID. |
| `identity_changed` | Сканирование выполнено другим аккаунтом. Выберите правильный аккаунт в MAX или начните добавление с новой меткой. |
| `label_in_use` | Выберите свободную метку. |

### Чаты, история и отправка

- При нескольких аккаунтах указывайте `account_id` для `max_list_chats`, `max_add_allowed_chat` и `max_disconnect`. Отключение удаляет локальную сессию выбранного аккаунта.
- Сохраните `allowed_chat_id`, который вернул `max_add_allowed_chat(max_chat_id=…, account_id=2)`. Даже если `max_chat_id` совпадает у двух аккаунтов, разрешения у них разные. `max_list_allowed_chats` показывает их по всем аккаунтам или по выбранному `account_id`.
- Для `max_get_messages`, `max_remove_allowed_chat`, `max_start_monitoring` и `max_stop_monitoring` достаточно `allowed_chat_id`. Если передан и `account_id`, он должен совпадать с аккаунтом чата.
- `max_send_message(allowed_chat_id=…, text="…", account_id=2)` создаёт зашифрованный черновик. Покажите пользователю аккаунт, адресата и текст. Только после явного согласия вызовите `max_confirm_send(request_id="…", account_id=2)`. Для отмены используйте `max_cancel_send`. Оба инструмента принимают и один `request_id`. Изменить отправителя при подтверждении нельзя. Повторное использование, истечение срока или отключение чата блокируют отправку.

### Как прочитать доступную историю MAX

Используйте `max_get_messages` с `paginated=true`. Начните с `max_list_allowed_chats()` и выберите активную запись (`is_enabled=true`). В примерах замените `account_id=2` и `allowed_chat_id=17` на данные **одной** записи. При каждом запросе LifeLog проверяет пользователя, аккаунт и разрешение. Чтение истории не отправляет сообщения, не меняет список мониторинга и его позиции.

Последние 100 сообщений и предыдущая страница в обозначениях MCP

```text
max_get_messages(allowed_chat_id=17, account_id=2, paginated=true, limit=100)
max_get_messages(allowed_chat_id=17, account_id=2, cursor="<next_cursor первой страницы>", limit=100)
```

Второй запрос нужен только при `has_more=true`. Курсор передавайте без изменений. Он привязан к пользователю, аккаунту, разрешённому чату и интервалу. Никаких записей для курсоров в БД не создаётся. Можно уменьшить `limit` в процессе обхода.

| Поле страницы | Значение |
| --- | --- |
| `messages` | Сообщения от новых к старым, при равном времени — по убыванию числового ID |
| `count` | Количество сообщений на этой странице |
| `newest_ms`, `oldest_ms` | Время крайних сообщений в миллисекундах Unix, оба значения `null` на пустой странице |
| `has_more`, `next_cursor` | Есть ли более старые сообщения в интервале и курсор для их получения. В конце возвращаются `false` и `null` |

Для анализа периода передайте в первом запросе `since_ms` (включительно) и/или `until_ms` (исключительно). Например, для 1 января 2025 года по UTC укажите `since_ms=1735689600000, until_ms=1735776000000`. Даты или курсор автоматически включают постраничный режим. По умолчанию поиск идёт от момента начала обхода до самой ранней доступной записи.

Полный обход через Python MCP SDK с подключённой сессией `session`

```python
async def max_history(session, account_id, allowed_chat_id, **period):
    args = dict(account_id=account_id, allowed_chat_id=allowed_chat_id,
                paginated=True, limit=100, **period)
    history = []
    while True:
        response = await session.call_tool("max_get_messages", args)
        if response.isError:
            raise RuntimeError("Не удалось получить страницу MAX")
        page = response.structuredContent["result"]
        history.extend(page["messages"])
        if not page["has_more"]:
            break
        args["cursor"] = page["next_cursor"]
    history.reverse()
    return history  # от ранних сообщений к поздним

history = await max_history(session, 2, 17)
day = await max_history(session, 2, 17, since_ms=1735689600000, until_ms=1735776000000)
```

У сообщения есть `id`, `chat_id`, `sender_id`, `time`, `text`, `type`, `out` и `raw`. В `raw.attaches` доступны метаданные вложений, в том числе тип звонка, длительность, участники и причина завершения, если MAX их передал. Большие целые за пределами безопасного диапазона JavaScript возвращаются десятичными строками, включая вложенные ID. Не преобразуйте их в `Number`.

Без новых параметров инструмент по-прежнему возвращает список. `after_message_id` фильтрует свежие сообщения по ID и несовместим с обратной пагинацией. По умолчанию выдаётся 20 записей. Размер страницы ограничен 100 и настройкой `MAX_MAX_MESSAGES_PER_REQUEST`. Короткая страница может иметь продолжение, ориентируйтесь на `has_more`.

При временном ограничении MAX подождите и повторите тот же запрос с тем же курсором. LifeLog перечитывает границу времени, удаляет повторы по ID и проверяет наличие следующей записи. Если MAX повторяет страницу или заполняет всё окно из 100 записей одной миллисекундой, временной курсор может оказаться неоднозначным. Тогда инструмент сообщает об ошибке. По результату такого запроса нельзя считать обход завершённым. Удалённые и недоступные сообщения не восстанавливаются. MAX может изменить доступную историю во время обхода.

После развёртывания обновите список инструментов MCP и проверьте наличие параметра `paginated`. На разрешённом тестовом чате запросите две страницы с `limit=3` и сравните их объединённые ID с выборкой `paginated=true, limit=6` за тот же интервал. Для проверки используйте только `max_get_messages`.

### Фоновый мониторинг

Запустите один процесс `python -m scripts.max_user_worker` с `MAX_USER_WORKER_ENABLED=true`. Он поддерживает отдельное WebSocket-соединение для каждого активного аккаунта с разрешёнными отслеживаемыми чатами. Интервал сверки задаёт `MAX_USER_WORKER_POLL_INTERVAL_SECONDS`. Уведомления содержат метку аккаунта и название чата без текста сообщения.

`max_get_new_messages(account_id=2)` сдвигает позицию чтения только для выбранного аккаунта. Без фильтра инструмент читает новые входящие по всем активным мониторам пользователя. Позиции чтения и уведомлений независимы.

---

# 7. Notification Dispatcher

Dispatcher работает отдельным процессом.

Он:

1. выбирает ожидающее событие;
2. атомарно захватывает его через PostgreSQL;
3. переводит в \`processing\`;
4. отправляет сообщение через Telegram Bot API;
5. при успехе устанавливает \`sent\`;
6. при временной ошибке возвращает событие в \`pending\`;
7. применяет exponential backoff;
8. учитывает \`retry_after\` Telegram;
9. отключает подписку после блокировки бота;
10. сохраняет результат обработки.

Используется processing lease, позволяющий повторно обработать зависшие события.

---

# 8. Privacy-safe notifications

Уведомления не передают в Telegram содержимое пользовательской записи.

Dispatcher отправляет нейтральные подтверждения, например:

\`\`\`text
Lifelog: сохранена запись memory #123.
\`\`\`

или:

\`\`\`text
Lifelog: сохранена запись finance_event #456.
\`\`\`

Telegram не используется как вторичная база пользовательского контента.

---

# 9. MCP transport

LifeLog запускается через **streamable HTTP transport**.

Основная точка входа:

\`\`\`text
app/main.py
\`\`\`

FastMCP работает в stateless HTTP-режиме.

Текущая конфигурация сервера:

\`\`\`text
host: 127.0.0.1
port: 8001
\`\`\`

Для внешнего доступа используется HTTPS reverse proxy. Transport security ограничивает допустимый host.

---

# Структура проекта

\`\`\`text
lifelog-mcp/
├── app/
│   ├── config/
│   │   ├── logging.py
│   │   └── settings.py
│   ├── core/
│   │   ├── auth_routes.py
│   │   ├── dependencies.py
│   │   ├── exceptions.py
│   │   ├── mcp.py
│   │   ├── oauth_provider.py
│   │   └── telegram_webhook_routes.py
│   ├── db/
│   │   ├── database.py
│   │   ├── migrations/
│   │   ├── models/
│   │   └── repositories/
│   ├── domains/
│   │   ├── contacts/
│   │   ├── events/
│   │   ├── files/
│   │   ├── finance/
│   │   ├── health/
│   │   ├── nutrition/
│   │   └── reminders/
│   ├── schemas/
│   ├── services/
│   ├── tools/
│   └── main.py
├── scripts/
│   └── notification_dispatcher.py
├── tests/
├── alembic.ini
├── requirements.txt
├── .env.example
├── README.md
└── server.py
\`\`\`

---

# Слои приложения

### \`app/tools\`

MCP interface layer — инструменты, доступные модели.

### \`app/services\`

Business logic — транзакции и правила предметной области.

### \`app/db/repositories\`

Детерминированные запросы к PostgreSQL через SQLAlchemy.

### \`app/db/models\`

ORM-модели PostgreSQL.

### \`app/schemas\`

Pydantic-схемы входных и выходных данных.

### \`app/core\`

MCP, authentication, OAuth и HTTP routes.

### \`app/domains\`

Каркас будущих доменов LifeLog.

---

# Миграции

Для схемы PostgreSQL используется **Alembic**. При развёртывании с нуля миграция `71a6d7a9b8f8` требует числовой Telegram ID владельца. Задайте его в окружении и выполните `alembic -x default_user_telegram_id="$DEFAULT_USER_TELEGRAM_ID" upgrade head`.

История схемы включает:

1. первоначальную структуру;
2. финансовые таблицы;
3. расширение финансовых категорий;
4. multi-user ownership;
5. OAuth storage;
6. Notification Outbox,
7. личные аккаунты Telegram и MAX (миграция MAX `c0d1e2f3a4b5`).

Применение:

\`\`\`bash
alembic upgrade head
\`\`\`

---

# Требования

- Python 3.12+;
- PostgreSQL;
- PM2;
- Nginx или другой reverse proxy;
- HTTPS;
- Telegram Bot API для уведомлений;
- Telegram OIDC credentials для OAuth.

Основные зависимости:

- MCP / FastMCP;
- SQLAlchemy 2.x;
- Alembic;
- psycopg 3;
- Pydantic Settings;
- PyJWT;
- httpx;
- cryptography.

---

# Конфигурация

Конфигурация загружается из \`.env\`.

Основные переменные:

\`\`\`text
DATABASE_URL
DEFAULT_USER_TELEGRAM_ID

AUTH_ENABLED

OAUTH_ISSUER_URL
MCP_RESOURCE_URL

TELEGRAM_CLIENT_ID
TELEGRAM_CLIENT_SECRET
TELEGRAM_REDIRECT_URI

JWT_SIGNING_KEY

TELEGRAM_BOT_TOKEN
TELEGRAM_BOT_USERNAME
TELEGRAM_WEBHOOK_SECRET
TELEGRAM_WEBHOOK_URL
MAX_SESSION_ENCRYPTION_KEY
MAX_USER_WORKER_ENABLED
MAX_USER_WORKER_POLL_INTERVAL_SECONDS
MAX_USER_AUTH_FLOW_TTL_SECONDS
MAX_SEND_CONFIRMATION_TTL_SECONDS
MAX_MAX_MESSAGES_PER_REQUEST
\`\`\`

Секреты не должны попадать в Git.

Используйте \`.env.example\` как шаблон.

---

# Запуск

## Виртуальное окружение

\`\`\`bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
\`\`\`

## Миграции

\`\`\`bash
alembic upgrade head
\`\`\`

---

# Запуск MCP через PM2

\`\`\`bash
pm2 start ".venv/bin/python -m app.main" --name lifelog-mcp
\`\`\`

Проверка:

\`\`\`bash
pm2 status
pm2 logs lifelog-mcp
\`\`\`

Перезапуск после изменения окружения:

\`\`\`bash
pm2 restart lifelog-mcp --update-env
\`\`\`

---

# Запуск Notification Dispatcher

\`\`\`bash
pm2 start .venv/bin/python \\
  --name lifelog-notification-dispatcher \\
  --cwd /root/lifelog-mcp \\
  -- -m scripts.notification_dispatcher
\`\`\`

Проверка:

\`\`\`bash
pm2 logs lifelog-notification-dispatcher
\`\`\`

---

# Telegram Webhook

Загрузка переменных:

\`\`\`bash
set -a
source .env
set +a
\`\`\`

Регистрация:

\`\`\`bash
curl --fail-with-body \\
  --data-urlencode "url=\$TELEGRAM_WEBHOOK_URL" \\
  --data-urlencode "secret_token=\$TELEGRAM_WEBHOOK_SECRET" \\
  --data-urlencode 'allowed_updates=["message"]' \\
  "https://api.telegram.org/bot\${TELEGRAM_BOT_TOKEN}/setWebhook"
\`\`\`

Проверка:

\`\`\`bash
curl \\
  "https://api.telegram.org/bot\${TELEGRAM_BOT_TOKEN}/getWebhookInfo"
\`\`\`

Если в ответе \`url\` пустой, webhook не зарегистрирован.

---

# Проверка системы

Минимальный smoke-test:

1. проверить PM2;
2. проверить PostgreSQL;
3. проверить Telegram webhook;
4. вызвать MCP \`ping\`;
5. создать memory;
6. создать finance event;
7. проверить \`notification_outbox\`;
8. проверить dispatcher;
9. убедиться в доставке Telegram-уведомления.

---

# Тестирование

В репозитории есть тесты для:

- подключения к БД;
- memory service;
- обработки ошибок memory;
- уведомлений;
- OAuth provider;
- финансовых запросов;
- \`remember\`;
- ошибок \`remember\`;
- изоляции данных между пользователями и аккаунтами MAX.

По умолчанию тесты используют временную SQLite. Для проверки QR установите тестовые зависимости с независимым декодером ZXing. Тесты используют фиктивные токены и не подключаются к мессенджерам.

```bash
python -m pip install -r requirements-test.txt
python -m pytest -q tests/test_auth_qr.py tests/test_max_*.py tests/test_telegram_*.py
```

Запуск:

\`\`\`bash
pytest
\`\`\`

---

# Текущий статус реализации

### Реализовано

- MCP server на FastMCP;
- streamable HTTP transport;
- PostgreSQL + SQLAlchemy;
- Alembic migrations;
- долговременная память;
- структурированный финансовый учёт;
- финансовые агрегаты и статистика;
- multi-user ownership;
- Telegram OIDC authentication;
- OAuth authorization server layer;
- JWT access tokens;
- refresh token rotation;
- token revocation;
- Telegram Bot API;
- Telegram webhook;
- Transactional Outbox;
- отдельный notification dispatcher;
- retry/backoff;
- privacy-safe notification payloads;
- тесты ключевых подсистем.

### Архитектурные заделы

В репозитории подготовлены доменные пакеты:

- contacts;
- events;
- files;
- finance;
- health;
- nutrition;
- reminders.

Они пока являются архитектурным каркасом, а не полностью реализованными пользовательскими модулями.

Отдельно выделен \`embedding_service.py\` под будущую семантическую работу с памятью.

---

# Архитектурные принципы

**1. MCP — интерфейс, а не база данных.**

MCP-инструменты не должны содержать всю бизнес-логику.

**2. AI не является источником истины.**

AI преобразует естественный язык в структурированную команду, а сервер выполняет операцию.

**3. PostgreSQL — источник истины.**

Фактические записи находятся в базе.

**4. User ownership проверяется на сервере.**

Изоляция пользователей реализована на уровне сервисов и запросов к БД.

**5. Уведомления не должны ломать основную транзакцию.**

Для этого используется Transactional Outbox.

**6. Каналы доставки отделены от бизнес-логики.**

Telegram — текущий канал, а Outbox допускает добавление новых каналов.

**7. Домены расширяются постепенно.**

Новые предметные области добавляются поверх существующего ядра без переписывания базовой инфраструктуры.

---

# 10. Database Backup

LifeLog includes a standalone PostgreSQL backup service.

The backup service is intentionally separate from the MCP server and Telegram Notification Dispatcher. It does not use `notification_outbox`.

### Backup flow

```text
PostgreSQL
    ↓
pg_dump -Fc
    ↓
AES-256-GCM encryption
    ↓
Telegram Bot API (sendDocument)
    ↓
Encrypted backup in Telegram
```

The backup is created once per day at the configured time.

### Configuration

Add the following variables to `.env`:

```text
BACKUP_ENABLED=true
BACKUP_TIME=09:00
BACKUP_TIMEZONE=Europe/Berlin
BACKUP_ENCRYPTION_KEY=<random-secret>
```

The encryption key is a secret and must never be committed to Git or written to logs.

The backup service uses the existing:

- `DATABASE_URL` for PostgreSQL connection information;
- `TELEGRAM_BOT_TOKEN` for Telegram Bot API access;
- `DEFAULT_USER_TELEGRAM_ID` as the Telegram recipient.

### Backup commands

Run a backup immediately:

```bash
.venv/bin/python -m scripts.backup --run-once
```

Run the backup/recovery validation:

```bash
.venv/bin/python -m scripts.backup --test
```

Decrypt a downloaded encrypted backup:

```bash
.venv/bin/python -m scripts.backup --decrypt <encrypted-file>
```

The decrypted dump should only exist temporarily and must be treated as sensitive data.

### PM2

Run the backup service as a separate PM2 process:

```bash
pm2 start .venv/bin/python --name lifelog-backup \
  --cwd /root/lifelog-mcp -- -m scripts.backup

pm2 save
```

Check the process:

```bash
pm2 status
pm2 logs lifelog-backup
```

The service keeps its own lock/state information to avoid duplicate execution after restarts.

### Security

- PostgreSQL backups use the custom `pg_dump -Fc` format.
- The backup is encrypted with AES-256-GCM before it is uploaded.
- Unencrypted temporary files are removed after successful encryption/upload and during failure cleanup.
- Encryption keys, database credentials and Telegram credentials are never included in the backup message.
- Telegram receives only the encrypted backup file.
- The backup job does not depend on the notification outbox.

### Recovery validation

The `--test` command validates the backup/recovery path without modifying the production database. It creates a temporary backup, decrypts it, verifies that the PostgreSQL dump is readable, and cleans up temporary files.

For a production restore, first decrypt the downloaded Telegram file and then restore the resulting PostgreSQL dump with the appropriate PostgreSQL restore tooling.

# License

Отдельная лицензия проекта в репозитории пока не заявлена.
