# Semantic-search quality evaluation

This evaluation must be run only after pgvector is available, the migration is
applied, `OPENAI_API_KEY` is configured, and the backfill has completed. It must
use the user's actual memory IDs and must not replace missing expectations with
invented results.

No similarity score or top-3/top-5 claim is recorded here yet: pgvector and an
OpenAI API key must be available first. Use the following 20 Russian queries
once their matching memories exist. For each, record expected `memory_id`,
top-3/top-5 inclusion, and the returned similarity score; mark unavailable
topics explicitly when real data does not cover them.

| # | Query | Expected real memory/topic | Top-3 | Top-5 | Similarity | Notes |
|---|---|---|---|---|---|---|
| 1 | Как я готовил домашнее вино? | приготовление вина | pending | pending | pending | |
| 2 | Что было с брожением вина? | приготовление вина | pending | pending | pending | |
| 3 | Какие решения я принимал по вину? | решения о вине | pending | pending | pending | |
| 4 | Что я записывал про машину? | автомобиль | pending | pending | pending | |
| 5 | Когда был сервис автомобиля? | автомобиль, событие | pending | pending | pending | |
| 6 | Что нужно сделать с автомобилем? | автомобиль, задача/факт | pending | pending | pending | |
| 7 | Какие решения были по LifeLog MCP? | LifeLog MCP, решения | pending | pending | pending | |
| 8 | Что я планировал для сервера LifeLog? | LifeLog MCP | pending | pending | pending | |
| 9 | Какие доработки памяти я записывал? | LifeLog MCP, память | pending | pending | pending | |
| 10 | Что было по работе на этой неделе? | работа | pending | pending | pending | |
| 11 | Какие у меня были доходы? | работа и доходы | pending | pending | pending | |
| 12 | Что я решил насчёт работы? | работа, решение | pending | pending | pending | |
| 13 | Какие были финансовые события? | финансовые записи | pending | pending | pending | |
| 14 | На что я тратил деньги? | финансовые записи | pending | pending | pending | |
| 15 | Что я получал как доход? | финансовые записи | pending | pending | pending | |
| 16 | Какие события были в семье? | семья и события | pending | pending | pending | |
| 17 | Что я планировал для семьи? | семья, решение | pending | pending | pending | |
| 18 | Какие факты я ранее сохранил? | ранее сохранённые факты | pending | pending | pending | |
| 19 | Какие важные решения я уже записал? | ранее записанные решения | pending | pending | pending | |
| 20 | О чём мне стоит помнить из прошлых заметок? | несколько релевантных записей | pending | pending | pending | |
