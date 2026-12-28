# RootWasp — local MVP

Локальная панель проектов и ИИ-агентов. Python 3.10+, стандартная библиотека, SQLite, статический HTML/JS. Нет аккаунтов, API-ключей, CDN и внешнего сервера приложения. По умолчанию слушает только 127.0.0.1:3000; не пробрасывайте порт в интернет (авторизации нет).

## Установка на Linux

На CachyOS / Arch, Fedora и Debian / Ubuntu (systemd, x86-64 или ARM64):

```bash
git clone https://github.com/szakharov-cmd/root-wasp.git
cd root-wasp
./install.sh
```

Запускайте скрипт от обычного пользователя, **не через sudo**. Если Git ещё не установлен,
установите его пакетным менеджером или скачайте архив репозитория через браузер и распакуйте.

Установщик:
- Проверяет Python 3.10+ (SQLite/TLS), Git, curl, tar и zstd; при необходимости
  устанавливает недостающие системные пакеты через pacman, dnf или apt (может запросить sudo).
- Скачивает [официальный Linux-дистрибутив Ollama](https://docs.ollama.com/linux)
  в приватный каталог `.rootwasp/runtime`. Не запускает удалённый install.sh и не меняет
  глобальную установку Ollama.
- Запускает два пользовательских systemd-сервиса: `root-wasp.service` и
  `root-wasp-ollama.service`. Оба доступны только на localhost; автозапуск при входе пользователя.
- Устанавливает `OLLAMA_NO_CLOUD=1`, ограничивает параллельность одним запросом
  и одной загруженной моделью. Модели и состояние Ollama находятся в `data/models` и
  `data/ollama-home`. Приложение обращается к приватному Ollama на порту 11435
  (независимо от обычного Ollama на 11434).
- При пустом хранилище моделей выбирает стартовую модель по VRAM/RAM:
  Qwen3.5 9B Q4 для NVIDIA GPU от примерно 12 GB, Qwen3 4B для менее мощных устройств,
  Qwen3 1.7B для малого объёма RAM. При очень малом RAM пропускает скачивание.
  Это эвристика, а не гарантия скорости/совместимости.

Нужен интернет и свободное место для первичного скачивания Ollama и моделей
(несколько гигабайт). Драйвер GPU должен быть установлен отдельно:
установщик не обновляет драйверы и не устанавливает дополнительный ROCm-пакет для AMD.
Для AMD GPU ускорение не гарантируется. Пакеты ОС и пользовательский systemd должны
быть рабочими. Windows/macOS пока не поддерживаются этим установщиком.

После установки откройте http://127.0.0.1:3000.

Другие варианты:

```bash
./install.sh --no-model                   # без загрузки модели
./install.sh --model qwen3.5:9b-q4_K_M     # конкретная локальная модель
./install.sh --help
```

В дальнейшем другие модели можно скачивать из интерфейса. Если раньше использовали
системный Ollama, его модели не копируются и не удаляются: RootWasp скачивает собственные
модели в изолированное хранилище. Уже скачанный приватный runtime используется повторно;
обновление приложения не обновляет автоматически версию Ollama.

## Управление и обновление

```bash
./start.sh
systemctl --user stop root-wasp.service
systemctl --user restart root-wasp.service
journalctl --user -u root-wasp.service -u root-wasp-ollama.service -n 100
```

Остановка приложения также остановит приватный Ollama.
Обновление приложения через UI: кнопка **Check updates** в верхней панели или
в разделе «Система и модели», затем **Установить обновление**. Показываются текущий и
последний коммиты. Приложение выполняет fast-forward из официального публичного
репозитория только по вашему подтверждению. Приложение отказывается менять checkout
с правками отслеживаемых файлов (показывает их список) или расходящейся веткой.
Неотслеживаемые файлы не блокируют проверку; слияние Git отклоняется, если обновление
перезаписало бы неотслеживаемый или игнорируемый файл. Во время выполнения задач
установка обновления также блокируется.
Отдельный пользовательский systemd-процесс переустанавливает конфигурацию и
перезапускает сервис; при этом модели, данные и Ollama runtime сохраняются.
Нет автоматической установки системных пакетов без терминала через UI. При сбое
установки выводится сообщение об ошибке (автоматического отката коммита пока нет).
Ручной вариант: `git pull --ff-only && ./install.sh --no-model`.
Для обновления приватного runtime: `./uninstall.sh && ./install.sh --no-model`.
При переустановке база, клоны и модели сохраняются.

## Удаление

```bash
./uninstall.sh                # остановить и удалить оба сервиса и приватный runtime
./uninstall.sh --purge-models # дополнительно удалить скачанные модели и профиль Ollama
./uninstall.sh --purge        # полностью удалить локальные данные (с подтверждением)
```

По умолчанию сохраняется `data/` с проектами, агентами, историей, управляемыми Git-клонами
и моделями. Опция `--purge` удаляет весь этот каталог, включая **незакоммиченные изменения**
в клонах. Перед удалением данных требуется ввести DELETE; для автоматизации предусмотрен
явный флаг `--yes`. Скрипт не удаляет исходный Git-каталог (его можно удалить целиком
после проверки резервной копии), не трогает внешние репозитории и чужие установки Ollama.
Общие системные пакеты (Python, Git, curl, tar, zstd) намеренно сохраняются: их могут
использовать ОС и другие программы. Не требуется вручную искать компоненты RootWasp.

## Перенос / распространение через GitHub

RootWasp работает локально, без аккаунтов и API-ключей. GitHub требует авторизации на
публикацию и скачивание приватного репозитория, но установка RootWasp из публичного
репозитория не требует GitHub-аккаунта. Уже скачанные модели и проекты работают офлайн.

Для резервной копии остановите сервис, скопируйте весь `data/`; при переносе абсолютные
пути в проектах нужно перепривязать через UI. Установите приложение на целевом ПК
через `./install.sh --no-model` (после копирования данных). Не публикуйте `data/`
и `.rootwasp/` в GitHub; они исключены из Git.

Режим разработки без установщика: `./start.sh` (использует отдельно настроенный
Ollama на 127.0.0.1:11434; самостоятельно задайте `OLLAMA_NO_CLOUD=1`).
Для установленной версии `./start.sh` запускает системные пользовательские сервисы.

## Работа

- Создайте проект, затем агентов. Каждый агент имеет локальную модель, контекст, роль, инструкции и разрешения.
- Публичные HTTPS-репозитории GitHub можно клонировать прямо из интерфейса. Приватный репозиторий предварительно скачайте своими средствами, затем подключите путь к уже существующей копии (только чтение).
- Управляемые клоны допускают запись только для агента с разрешением write. Не включайте write для незнакомого кода. Просматривайте изменения вручную: `git -C data/repos/ID/PROJECT-NAME diff`. Автоматического push нет.
- Назначьте Producer с инструментом delegate, Developer с list/read/write и QA с list/read. Producer может фактически вызвать другого агента, если модель поддерживает tool calling. В журнале видны отдельные вызовы.
- Ограничены глубина делегирования, число вызовов и размер файлов; очередь выполняет 1 верхнеуровневую задачу одновременно. История поручений хранится в SQLite. При перезапуске незаконченные задачи помечаются interrupted, не возобновляются автоматически.
- На странице «Система и модели» отображаются NVIDIA GPU (nvidia-smi), Linux RAM, CPU и модели Ollama. Совместимость приблизительная. Команда оценивается по самому тяжёлому последовательному запросу, а не сумме весов. Фактическое распределение проверьте через `ollama ps`.

## Чат команды и управляемые поручения

В проекте откройте «Чат команды» → «Настроить команду». Назначьте руководителя,
независимого QA (другого агента) и создайте хотя бы одного исполнителя. Все остальные
агенты проекта могут быть исполнителями. Можно выбрать лимиты вызовов модели,
активного времени и число попыток на этап, а также согласование плана.

- **Обсудить с руководителем**: обычный ответ с недавним контекстом, доступны только
  разрешённые чтение и список файлов; записывать или делегировать нельзя.
- **Поручение команде**: руководитель формирует структурированный план до 6 этапов
  с критериями приёмки, назначениями и зависимостями от предыдущих этапов.
  При включённом согласовании исполнители ждут подтверждения пользователя.
  Платформа сама запускает этапы последовательно, передаёт результаты зависимостей
  и вызывает отдельного QA после каждого этапа. FAIL возвращает этап исполнителю
  до достижения установленного числа попыток. Непринятый этап блокирует дальнейшие
  этапы, итог имеет статус «Требует решения», а не «Готово».
- «Продолжить» возобновляет незавершённый этап и, если лимит исчерпан, пополняет
  только исчерпанные ресурсы (+2 попытки, +24 вызова, +20 минут соответственно).
  «Увеличить лимиты» позволяет вручную добавить до 12 попыток на этап, 120 вызовов
  и 180 минут за одно подтверждение, даже если исходный лимит уже был максимальным.
  Автоматического бесконечного продления нет; метрики суммируются. Принятые этапы,
  завершённые ответы и части QA сохраняются. Незавершённый вызов агента повторяется
  с начала текущего этапа, записанные файлы остаются.
  «Начать заново» создаёт новое поручение с тем же ТЗ и референсами и текущими
  настройками команды. Старые отчёты сохраняются; отката рабочих файлов нет.
  Менять исходный репозиторий между возобновлениями нельзя, отозванные разрешения
  не восстанавливаются. Старый отказ из-за длины результата можно повторно проверить.
- Экран открытой задачи показывает только её детали. Ошибки, пауза, QA FAIL
  и согласование выделены в верхней карточке действий. Если QA возвращает
  NEEDS_USER с обязательным уточнением, работа останавливается без новых попыток;
  пользователь может ответить прямо при продолжении. Передачи отображаются
  горизонтальной цепочкой, длительность вызовов — по временным дорожкам агентов.
- Длинный результат проверяется частями, с сохранением заключений каждой части.
  Для PASS нужны успешные проверки частей и итоговая оценка согласованности
  и покрытия критериев. Это не заменяет запуск тестов. При недостатке контекста
  или доказательств QA может вернуть FAIL.
- QA оценивает текст результата по критериям и возвращает PASS/FAIL с замечаниями.
  Это **семантическое ревью моделью**, не реальное выполнение тестов или сборки.
  Для работы с файлами исполнителю всё ещё нужны явные разрешения и управляемый клон.
- План, утверждение, промежуточные результаты, замечания и метрики сохраняются
  в SQLite. При паузе завершённые этапы не повторяются. Пауза/отмена происходят
  на границе этапа, не обрывают активный запрос Ollama; после перезапуска можно
  вручную продолжить прерванное поручение. Незавершённый вызов может повториться
  (включая его ещё не подтверждённые операции с файлами).
- Глобально сохраняется очередь по одному исполнению; лимиты считаются для одного
  поручения. Статистика включает число вызовов, входные/выходные токены из Ollama
  и время запросов. Лимит активного времени не включает ожидание согласования
  или паузу, а при аварийном завершении метрики незавершённого запроса могут быть неполными.
- Старый режим прямых поручений в «Агенты» и «Задачи» остаётся доступен, с прежней
  свободной делегацией. Чат использует недавние результаты, а не неограниченную память.
  Полноценная долговременная память и исполнитель тестов — дальнейшие этапы.

## Генерация ответов и диагностика

Один вызов модели получает до 4096 токенов (пропорционально контексту).
При обрезанном или пустом ответе повторяется только текущий шаг с увеличенным
бюджетом до 8192 токенов: уже выполненные делегирования и результаты инструментов
остаются в контексте. Если повторение не помогает, задача помечается ошибкой
с указанием причины и количества токенов. Журнал показывает скорость генерации,
число токенов и причину завершения. Незавершённые вызовы инструментов не исполняются.

Для Qwen3 / Qwen3.5 по умолчанию отключён thinking для большей скорости и
снижения риска израсходовать весь бюджет до ответа. Для включения reasoning
в первом запросе установите переменную `STUDIO_QWEN_THINK=1` в окружении
`root-wasp.service` (через пользовательский systemd drop-in); повторный запрос
всё равно использует быстрый режим. Остальные модели используют свои настройки.
Это политика исполнения, а не гарантия качества ответов.

## Ограничения MVP

Нет регистрации, облачного inference, доступа извне localhost, OAuth, автоматического запуска произвольного shell, OpenCode, Godot CI, RAG, планировщика и автоматического QA. Агентам разрешены только ограниченные инструменты файлов и делегирования. Простая изоляция папок не является полноценным OS sandbox; не используйте для недоверенного кода. Настоящий runner (OpenCode в контейнере и Godot тесты) — следующий этап. Установщик отключает облачные функции приватного Ollama; в режиме разработки с внешним Ollama это нужно сделать самостоятельно. Загрузка моделей и GitHub-клонирование используют интернет; уже скачанные репозитории и модели можно использовать без сети.

## Тестирование

```bash
python3 -m unittest discover -s tests -v
bash -n install.sh uninstall.sh lifecycle.sh start.sh
```
Тестовый LLM и systemd в интеграционных тестах замоканы. Реальную скорость, tool calling конкретной модели и качество агента проверяйте на целевой GPU.

### Исполнитель кода (Python, локально)

В настройках Developer и QA включите инструмент «Запуск Python и тестов в песочнице».
Для проектов, где **каждый этап** представляет собой программный код, в настройках
команды можно включить «Требовать реальные Python-тесты для каждого этапа».
Для дизайнерских и сценарных проектов оставьте этот режим выключенным. При включении
QA должен вызвать тестовый инструмент; обычный текстовый отчёт или ноль тестов
не принимаются. Тесты не заменяют независимое ревью и не гарантируют полное покрытие.

- `run_python`: исполняет переданный код; успешный запуск не эквивалентен тесту.
- `run_python_tests`: запускает unittest, импортирующий переданную реализацию как
  `solution.py` (репозиторий не требуется).
- `run_tests`: запускает unittest discovery в снимке подключённого проекта при
  наличии разрешения на чтение; директория по умолчанию — корень. Снимок ограничен
  1000 файлами / 64 MiB, обычные кэши, символьные ссылки и известные имена секретов
  исключаются. Не подключайте к агенту репозиторий с чувствительными данными.

Запуск выполняется через Linux Bubblewrap: отдельные namespaces, без сети,
без домашней директории, с системными библиотеками и снимком проекта только для
чтения. Для временных файлов — ограниченный tmpfs. Максимум 30 секунд на запуск,
ограничения ресурсов на процесс, ограниченный вывод. Лимит процессов учитывает уже работающие потоки текущего пользователя и не повышает системный лимит. Если изоляция недоступна,
исполнение запрещено; запуска без песочницы нет. Не является защитой от всех
уязвимостей ядра или от недостоверных тестов, написанных самой моделью.
Поддерживаются только Python и стандартная библиотека; произвольные shell-команды,
установка пакетов и Godot пока не поддерживаются.

При новой установке `install.sh` установит системный пакет bubblewrap при необходимости.
При обновлении через UI, если пакет отсутствует, однократно выполните
`./install.sh --no-model` из каталога RootWasp; модели не перекачиваются.
Общие системные пакеты не удаляются деинсталлятором, чтобы не сломать другие приложения.
В разделе «Система и модели → Исполнитель кода» кнопка «Проверить песочницу» запускает встроенный unittest без LLM.
Журнал «Исполнение кода» показывает код выхода, число тестов, время и stdout/stderr.

### Рабочая область проекта

- **Обзор:** новое поручение, выбранная активная задача и компактные недавние задачи.
- **Задачи:** список с поиском, отдельный архив с восстановлением. Активную задачу
  сначала остановите или завершите. Архивирование не удаляет историю.
- **Артефакты:** в локальной SQLite сохраняются версии фактически записанных
  агентами файлов, результаты этапов и итоговые отчёты, исходники и вывод Python
  executor. Файлы можно открыть и скачать. Это текстовые артефакты, не сборки или
  изображения; сгенерированный ответ хранится как Markdown, а не автоматически
  разбирается на отдельные файлы. Старые сохранённые результаты и доступная
  история журнала мигрируют при первом запуске новой версии.
- **Журнал:** сохранённые события проекта и отдельной задачи, включая вывод
  исполнения кода. Логи системных служб по-прежнему доступны через journalctl.
- **Таймлайн задачи:** фактические вызовы модели по агентам и реальные передачи
  между агентами; ранние задачи не имеют задним числом восстановленных интервалов.
- **Ресурсы:** CPU, RAM, NVIDIA GPU и VRAM с выборкой примерно раз в 2 секунды
  в ходе активного исполнения. Это нагрузка машины целиком, не атрибуция к
  отдельному процессу. История сохраняется локально; при длинной задаче график
  показывает прореженные измерения.
- **Остановить:** отключает только локальное HTTP-соединение текущего модельного
  вызова и прерывает исполняемый sandbox (если он активен). Не останавливает
  общую службу Ollama, не выгружает модель принудительно, не откатывает уже
  записанные файлы. Отмена инференса зависит от реакции Ollama на отключение;
  между инструментами проверяется флаг остановки.
- **Корзина:** проект можно восстановить или окончательно удалить записи
  RootWasp с подтверждением названия. При окончательном удалении через UI
  управляемая копия удаляется; перед этим можно скачать ZIP. Перед удалением
  активные задачи нужно завершить или остановить. Внешние файлы не удаляются.

Данные, артефакты, события, история измерений хранятся в
`data/studio.db`. Обновление через Check updates выполняет миграцию автоматически.

### GameDev: рабочий проект Godot 4

В разделе **Игра · Godot** можно создать локальный проект с минимальной 2D-сценой,
подключить GitHub или импортировать управляемую копию уже существующего Godot-проекта.
В управляемом проекте есть редактор текстовых файлов, поиск, загрузка пользовательских
PNG/JPEG/WebP, WAV/OGG/FLAC и шрифтов (до 8 МиБ каждый), контрольные точки Git и
восстановление версии с автоматическим предварительным локальным коммитом.
Импорт локальной папки сохраняет оригинал, копирует исходники без .git/кэшей и
не переносит старую историю Git. Сам GitHub не изменяется без действий пользователя.

**Установка движка.** Если Godot 4 уже установлен как `godot` или `godot4`, RootWasp
использует его. Иначе на Linux x86_64 можно установить приватный редактор Godot 4.5.1
из официального релиза с проверкой SHA-256:

```bash
cd ~/root-wasp
./install.sh --no-model --with-godot
```

Ollama и модель не скачиваются повторно. Для ARM используйте установленный локально
Godot 4. Приватный движок хранится в `.rootwasp/godot` и удаляется общим uninstall.
Песочница требует Bubblewrap; если он не может создать namespace, исполнение
запрещено. Не выключайте системную изоляцию ради запуска.

**Команда.** Кнопка «Создать команду разработки» создаёт Producer, Developer и QA
с выбранной установленной LLM, если проект пуст по агентам. Для существующей
команды включите инструменты чтения, списка/записи у Developer, чтения и Godot у
QA (без записи) и Godot у Developer. В настройках команды выберите обязательные
Godot-тесты вместо Python-тестов. Каждый программный этап должен записывать
реальный код в проекте и проходить независимые GDScript-проверки. Для чистого
сценария/дизайна воспользуйтесь режимом обсуждения.

- `godot_check`: импорт и 120 кадров запуска главной сцены в headless-режиме.
- `godot_test`: импорт и smoke test, затем независимый GDScript, который загружает
  проектные классы/сцены и проверяет критерии. QA пишет скрипт `extends SceneTree`,
  завершает его с кодом ошибки при провале и выводит `ROOTWASP_TESTS_PASSED: N`
  только после успешных проверок. Этот маркер и отсутствие зарегистрированных
  ошибок не гарантируют достаточного покрытия тестами.
- `edit_file`: заменяет строго один совпадающий фрагмент исходника, поэтому не
  нужно каждый раз отдавать целый файл модели.
- «Проверить запуск», «Собрать PCK» и «ZIP исходников» — отдельные задачи очереди,
  не использующие LLM. Сборка PCK импортирует, запускает проект, экспортирует
  пакет с отдельным Linux preset в снимке и smoke-тестирует сам пакет.
  Скачанный PCK запускается **соответствующей версией** Godot:
  `godot --main-pack ~/Downloads/game.pck` (в UI указан фактический путь движка).
  ZIP распаковывается и открывается через project.godot. Проверка не эквивалентна
  визуальному или интерактивному тестированию.

Игра запускается в изолированном временном снимке: исходники только для чтения,
изменения импорта — в tmpfs, сети и домашней папки нет; отдельно разрешена запись
одного файла PCK. Ограничения на снимок — 2500 файлов и 128 МиБ, на PCK — 128 МиБ,
на прогон — 120 секунд. Системные лимиты не повышаются. Не подключайте проекты
с чувствительными файлами. Тесты не устанавливают плагины и зависимости из сети.

Сборки хранятся в `data/builds`, метаданные/журнал/артефакты — в SQLite. Удаление
проекта навсегда очищает его сборки при доступности файлов, исходный репозиторий
остаётся. Пока это пайплайн Godot 4 + GDScript для локальных прототипов, не
визуальный редактор сцен, не генератор продакшен-арта и не самостоятельный
Steam-релиз: PCK требует движок. Standalone-экспорт с шаблонами и интерактивное
тестирование в UI пока не поддерживаются.

## Project-specific environments

RootWasp is not tied to Godot. New projects select an environment profile in the
creation form and can optionally initialize an independent Git workspace.
Existing installations migrate automatically using their agent permissions,
QA requirements and the presence of a root `project.godot` file.

| Profile | Workspace and tools |
| --- | --- |
| General / assistant | README and shared project documents; file tools and delegation |
| Python / software | Python starter, unittest example, sandboxed execution and optional required Python QA |
| 2D game / Godot | Godot 4 starter, GDScript checks, tests, game builds |
| Design / visual assets | Design brief, assets and deliverables; SVG/text editing, asset import/download; detection of Inkscape, Krita, Blender and GIMP |
| Custom | Choose any combination of Python, Godot and design capabilities |

Open **Окружение** to view and change the configuration and see runtime
availability. The workspace files, Git history, existing team and models remain
unchanged when switching profiles; a template is applied only when initializing
an empty workspace. Finish or stop active jobs before changing an environment.
If the team requires a test mode, disable/change that requirement in the team
settings before removing its runtime capability. Historical workflows cannot be
extended under a different saved environment.

Open **Файлы** (or **Дизайн и файлы**) to create/import a workspace, browse files,
edit supported text formats, upload assets (up to 8 MiB), download assets and
create/restore Git checkpoints. The original source is preserved when importing
a local checkout. To clone an existing GitHub repository, leave automatic
workspace initialization unchecked when creating the project.

Runtimes are shared on the machine to save disk space and RAM, but agent tools
are allowed only if both the project capability and the agent's permission
permit them. Python and Godot execute in the existing Bubblewrap sandbox, with
no host fallback; installing an engine does not grant agents access to it in
other projects. This is capability isolation, not a separate container or
package environment per project. Godot remains optional:
`./install.sh --no-model --with-godot`. Inkscape has a sandboxed CLI adapter for SVG inspection/export. Other design
editors are detected in PATH and operated manually; there is no general shell.

Extension points: `project_env.py` registers profiles and capability metadata,
`server.py` enforces runtime permissions, and adapters provide scoped tools.
Adding a new executable capability requires an explicit backend adapter,
permission checks and an isolated runner; arbitrary shell commands are not
accepted as environment definitions.

## Project management and component setup

- Task numbers start at 1 per project. Existing tasks are numbered by their
  original insertion order during migration; internal global IDs remain stable.
- **Настроить проект** edits the name and description. New managed workspaces
  are stored in `data/repos/<project-id>/<project-name>`; project names are
  converted to safe folder names. In **Репозиторий** rename the local checkout
  (including migrating a legacy ID-only directory), open it in the local
  graphical file manager via `xdg-open`, or download an archive. Renaming a
  local folder does not rename a remote GitHub repository.
- Provide the path to an existing project in the new-project dialog, or use
  **Импорт папки** in an empty project. A managed snapshot is created (512 MiB,
  12,000 regular files; protected names and links excluded), with a new Git
  history; the source stays unchanged. To retain Git history, connect/import
  through GitHub (shallow clone) or retain your original Git checkout.
  The scan checks up to 3,000 files, depth 3, and suggests known capabilities
  from Godot/Python/design markers; Node.js, Rust, Unity and Unreal markers
  are reported as unsupported adapters. No project code or manifests execute
  during scan. Apply the suggested capabilities in **Окружение**.
- Godot is discovered in PATH and common native install locations (including
  ordinary user and Steam directories). Choose a trusted global executable
  or enter its absolute path. Flatpak/AppImage cannot be mounted as native
  binaries into the existing sandbox; use a native Godot 4 executable or
  **Установить для проекта**. The private download runs in the background,
  verifies the pinned 4.5.1 SHA-256, and stores the native binary under
  `data/components/<project-id>`, outside the Git tree. x86-64 only.
  It does not modify the global installation, reinstall Ollama or use sudo.
  Python dependencies and design editor installation are not yet automated.
- Trash is reversible; final deletion in the UI removes the managed checkout
  and project-private components, but never deletes external source folders
  or remote GitHub repositories. Before deletion, use **Архив репозитория**:
  ZIP includes regular working files and regular Git metadata/history,
  excluding protected names, generated caches and symlinks (2 GiB and 50,000
  file limit). Sensitive material can still be present in Git history, so
  keep the archive private. This archive is not a full database/agent backup.
- Enable **Интернет-ресерч** for an individual agent if desired. It can search
  DuckDuckGo and read public HTTPS text pages, storing returned source evidence
  as task artifacts. No credentials, uploads, private IP destinations or
  arbitrary commands; redirects are checked and HTTPS connections pinned to
  public resolved IPs. Search queries and URLs are sent externally. Do not send
  confidential project information. Some sites may block automated searches.
  Code/engine sandboxes remain offline.
- **Таймлайн** shows an animated flow of actual recorded handoffs (last 24),
  active agents, and the original duration chart and handoff history. Reduced
  motion preferences disable animation.

## Universal adapters and design workflow

Adapters are registered by trusted application code in `builtin_adapters.py`
using the `Adapter` / `Tool` contract in `adapter_registry.py`. The catalog
(`GET /api/adapters`, also returned by `/api/environments`) describes the
required capability, individual agent permission, typed tool schemas, runtime
status, supported configuration modes and optional manual operations. UI
project environment cards and agent tool choices are generated from the
registry. To add another adapter, implement status/configure/execute, register
its declared tools and capability, and provide adapter-specific validation and
sandboxing. The dispatcher checks the task's project, environment, tool ID,
required agent permissions and argument names before invoking the adapter.
There is no arbitrary command/hook facility or automatic loading of Python from
project folders. Only trusted, reviewed application adapters can register tools.

The existing Python and Godot agent execution tools are now routed through the
registry. Godot retains its established project editor and build API. The
first new adapter is Inkscape 1.x, available under the Design capability.
In **Окружение → Адаптеры**, enable or disable individual capabilities, see
native runtime status, and choose a global executable where supported.
For an empty managed Design project, **Создать команду дизайна** creates
an Art Director, Designer and independent QA agent using an installed local
model. Individual agent permissions can also be edited as usual.

The Inkscape adapter uses the existing Bubblewrap no-network sandbox. It accepts
only self-contained UTF-8 SVG, without DTD/entities, script, active foreign
objects, or linked external assets (embedded PNG/JPEG/WebP links are allowed).
The SVG is copied to an isolated read-only input directory. Only a temporary
output directory is writable by the renderer. Output is checked before
saving to a new path in a managed project; existing files are never overwritten.
The runner is time/resource bounded, and must fail if isolation is unavailable.
System font configuration is exposed read-only; user-specific fonts and
external asset references are not supported in this initial adapter.

- `inkscape_inspect` (read and Inkscape permission): reports real document
  geometry and object bounds; not visual QA.
- `inkscape_export` (read, write and Inkscape permission): exports PNG, PDF or
  EPS. It accepts page/drawing area, DPI (36–600), optional PNG width/height
  (up to 8192 per dimension and 32 Mi pixels), PNG background #RRGGBB and
  opacity, PDF version 1.4/1.5, optional text-to-path for vector formats.
  Width/height override DPI in the Inkscape CLI; if both dimensions are
  supplied the output must match both (no distortion). The output header,
  dimensions or format are checked. Completion records source, settings,
  output paths, and sizes in task artifacts; files are available to download
  directly in the task and in **Файлы**. Source SVG remains editable.
- Manual export/inspection is available from the adapter card and queues a
  normal stoppable task, without running a language model. Install a native
  Inkscape 1.x with the distribution's package manager if it is missing
  (on CachyOS/Arch: `sudo pacman -S --needed inkscape`); the adapter detects
  or lets the user select the installed executable. It does not install
  system packages from the web UI in this version.

Blender, Krita and Adobe Illustrator automation are future adapters,
not implemented integrations. No native .ai export, CMYK prepress validation,
automated image generation, or visual assessment of generated output is claimed.
A PDF/SVG may be opened in supported vector editors for further editing.

### Reference images on tasks

Attach up to three PNG/JPEG image references, each at most 4 MiB and 8192 px
per side (24 Mi pixels maximum), when sending a team request or an individual
agent task. References are stored with the task in SQLite, displayed in its
detail view, scoped to its project, and deleted at permanent project deletion.
They do not enter Git or web-research requests automatically. The server checks
Ollama's local model metadata for the `vision` capability; supported models get
base64 images on the latest user message, including planning and QA calls.
Other models receive only names and dimensions plus an explicit instruction
not to claim they saw the reference. The journal records this capability result
per agent. Models with vision still need to support the requested tool calling
and/or structured response mode for a given workflow. Reference images use
additional model context and VRAM. Repository ZIP archives do not include task
images or database contents.

### Запись результатов модели

Разрешение агента «Запись и редактирование файлов проекта · сохранение артефактов»
открывает `write_file` / `edit_file` (только управляемый клон), а также
`save_artifact(name, content)` для отдельного текстового файла до 128 КиБ,
который сохраняется в артефактах поручения даже без репозитория. Это разрешение
не включается автоматически у существующих агентов; независимый QA и режим
обсуждения остаются без записи.

### Итоговые файлы, названия и доработка поручений

- На вкладке результата отображаются фактически записанные проектные файлы,
  экспорт адаптеров, явно сохранённые `save_artifact` документы и сборки Godot.
  Технические логи и автоматически сформированные отчёты не считаются итоговыми
  файлами. Текстовые записи имеют снимок в SQLite; если оригинал изменён или
  удалён, показывается соответствующая пометка. Экспорты проверяются по наличию
  и размеру файла. «Открыть папку» создаёт отдельную копию доступных результатов
  в `data/results/<project_id>/<task_id>/files-…` (до 512 МиБ за операцию);
  изменения этой копии не изменяют рабочий репозиторий. Копии удаляются при
  окончательном удалении проекта.
- План включает смысловое название, признак обязательных файлов и список
  ожидаемых путей. Самостоятельная задача может явно потребовать итоговые
  файлы через чекбокс; распознаются также явно запрошенные форматы.
  Если требуемый файл не зарегистрирован как результат этой задачи или
  отсутствует, статус «Готово» не выставляется даже при позитивном тексте модели.
  Проверка существования не заменяет проверку визуального качества и формата.
- Название задачи можно переименовать; автоматическое название не заменяет
  введённое вручную. Старые командные задачи получают название из плана.
- Выбор предыдущего поручения в форме новой задачи или «Доработать» создаёт новую задачу с привязкой к исходной, выдержками ТЗ
  и отчёта, списком файлов и прежними референсами (можно отключить наследование
  или прикрепить новые, суммарно до трёх). Агент с разрешением чтения может
  запросить полный текст артефакта предыдущей задачи через `read_prior_artifact`
  по частям. Контекст ограничен по объёму; исходная задача и её снимки сохраняются,
  но рабочий проект может быть изменён новым поручением. Повторный запуск
  использует тот же связанный контекст.
- Отчёты и Markdown-артефакты отображаются локально: заголовки, списки,
  таблицы, код, ссылки и цитаты. HTML и внешние изображения из ответа модели
  не выполняются и не загружаются.

### Визуальный шаблон: прямой запуск моделей + Inkscape

Шаблон включает Art Director, Image Artist, Vector Designer и Visual QA.
В «Система и модели» загрузите графическую модель, затем назначьте её Image Artist.
RootWasp автоматически устанавливает приватный Python 3.12, PyTorch CUDA 12.8 и
Diffusers. Он запускает один доверенный процесс инференса без HTTP-сервера,
с внешней сетью для загрузки зависимостей/конфигураций и offline-режимом генерации.
Поддерживаются text-to-image и img2img (путь к файлу или приложенный референс),
seed, размер, шаги, CFG и denoise. На каждом вызове выгружается Ollama, а
по завершении или остановке завершается процесс генерации. Для векторных
макетов используется Inkscape; PNG не является редактируемым вектором.
Проверка фактических пикселей остаётся задачей vision-модели QA.

Пути: `.rootwasp/image-runtime` (зависимости), `data/image-models` (веса).
Для установки понадобится Linux x86_64 с NVIDIA и десятки ГиБ свободного места.
При переходе со старой версии сервис переносит управляемые веса и назначения
агентов, заменяет устаревшие разрешения и имена инструментов. Внешние старые
подключения больше не используются; выберите модель из каталога. Старую
приватную среду ComfyUI можно удалить кнопкой в «Система и модели» → «Локальные
движки» после переноса. Внешние установки и пользовательские данные не удаляются.

При окончательном удалении проекта можно удалить его приватные компоненты и
неиспользуемые общие компоненты/графические модели. Сервис сохраняет файлы,
если другие (включая архивированные) проекты используют их.

### Шаблоны команд

При создании проекта можно сразу создать команду по профилю (при наличии
локальной модели); это опция, включённая по умолчанию. Существующий пустой
проект: «Команда» или «Обзор» → «Создать команду по шаблону». Шаблоны:
универсальный (Coordinator/Analyst/Assistant/QA), Python (Lead/Architect/
Developer/QA), Godot (Producer/Game Designer/Game Developer/QA), визуальный
(Art Director/Image Artist/Vector Designer/Visual QA), пользовательский
(специалисты по выбранным адаптерам). Настраиваются руководитель, независимый
QA и согласование плана; модели можно переназначить индивидуально.
Интернет-ресерч по умолчанию выключен. Дополнительные обязательные тестовые
гейты можно включить вручную для проекта. Готовые команды не перезаписываются.

### Очистка компонентов при удалении проекта

Переместите проект в корзину, затем нажмите «Удалить навсегда». Диалог
покажет приватные компоненты проекта и установленные общие компоненты
подходящих адаптеров. Можно отдельно выбрать удаление среды генерации,
SDXL, собственных графических checkpoint-файлов и встроенного общего Godot.
Отображается сумма логических размеров файлов, а не гарантированное
освобождение места на диске (например, из-за hardlink/CoW).

RootWasp проверяет ссылки всех проектов, включая находящиеся в корзине;
назначения моделей отключённых адаптеров тоже учитываются. Для Godot
без явно выбранного движка учитывается общий встроенный движок.
При наличии активных задач общая очистка блокируется. Зависимости
повторно проверяются сервером при подтверждении. Если состояние изменилось,
проект остаётся в корзине и нужно открыть диалог заново.
Удаляются только известные пути управляемых компонентов RootWasp.
Внешние установки, системный Python/Inkscape и языковые модели не
удаляются. При снятой галочке общий компонент остаётся на диске.
`./uninstall.sh` удаляет встроенные среды, сохраняя модели;
`--purge-models` удаляет также управляемые веса, `--purge` — все данные.

### Единый каталог моделей
В «Система и модели» нажмите «Добавить модель». Поддерживаются:
- Ollama: локальный тег (например, `qwen3.5:9b-q4_K_M`).
- Hugging Face GGUF: публичный репозиторий `owner/repo` или его URL, необязательно квантизация (`Q4_K_M`) или имя GGUF-файла. Ollama скачивает совместимый GGUF.
- Hugging Face SD 1.x/SDXL: публичный репозиторий и точный путь к полному `.safetensors` checkpoint (UNet, VAE, text encoder). Проверяются размер, SHA-256 и структура заголовка; скачивание привязано к ревизии. LoRA, FLUX, SD 2.x, отдельные компоненты и произвольные Transformers-модели пока не поддерживаются. Gated/private repos и токены не поддерживаются.

Теги `llm`, `vision`, `visual`, `image-generation`, `coding`, `thinking`, `tools`, `embedding` и другие можно фильтровать и дополнять вручную. Автоматические теги берутся из возможностей Ollama и некоторых имён моделей, а не из бенчмарков. Оценка памяти не гарантирует скорость или успешность инференса.

В проекте с возможностью генерации изображений в настройках агента выберите установленную языковую и графическую модели. Первая управляет процессом, вторая создаёт изображение; RootWasp сам запускает локальный движок. Графические модели запускаются напрямую через локальные библиотеки; отдельный графический сервер не нужен. Для управляемого графического движка требуется Linux x86_64 с NVIDIA, свободное место под среду и веса (десятки ГиБ). Удаление весов защищено от удаления назначенных моделей; при окончательном удалении проекта доступны использованные графические checkpoint-файлы, если другие проекты их не используют. Интернет требуется лишь для скачивания и отдельно разрешённого исследования.

### Импорт Hugging Face по URL и visual QA

В «Система и модели» → «Добавить модель» выберите «Hugging Face · импорт по ссылке».
Проверка URL показывает доступность, архитектуру, объём весов и примерную
совместимость с RAM/VRAM. Для GGUF и одиночных checkpoint выбирается файл;
для полного Diffusers-репозитория используются только проверенные файлы
конфигураций/токенизаторов и safetensors из фиксированной ревизии. Поддерживаются
SD/SDXL, ZImagePipeline и Krea2Pipeline (text-to-image для последних двух).
Новая версия Diffusers устанавливается при первом импорте pipeline.
Закрытые/gated модели (включая официальный Krea-2-Turbo) требуют разрешения
владельца и не скачиваются анонимно. Сервис не выполняет облачный инференс
и не обходит механизм принятия лицензии. Поддержка архитектуры не означает,
что полные веса помещаются в память конкретной машины.

Visual QA проверяет каждый результат отдельным запросом с референсами;
превью могут уменьшаться до 768 или 512 px без изменения оригиналов.
Текстовая QA больше не повторяет изображения. При ошибке переполнения
контекста RootWasp выполняет ограниченную повторную попытку, при наличии
памяти — с большим контекстом (автоматически максимум 32K). Если ошибка
осталась, настройте контекст агента в «Команда» и нажмите «Продолжить»:
для ошибки контекста новый размер применяется к сохранённому поручению
без повторного выполнения завершённых работ. Все повторы учитываются
в лимите вызовов.


### Stage-level output verification

The workflow plan now declares each stage's output kind (text, files, image)
and the actual relative paths that stage must create. Concept stages receive
text-only QA, not an instruction to inspect nonexistent images. Production
stages must have live verified files recorded by the assigned executor during
that attempt. A raster stage requires readable PNG/JPEG export evidence; a
report or a reference image does not qualify. Only the verified stage outputs
are supplied to visual QA. A missing output is a platform validation failure,
not a QA model verdict: the design workflow retries the producing stage within
its existing round, call and time limits. If it cannot produce the file, the
task stops with the missing-output reason and can be continued. Existing plans
are migrated conservatively using their declared paths and executor tools;
legacy passes without evidence can be reopened before downstream work.


### Hybrid design team and Z-Image memory

The Design / visual assets template now has Art Director, Image Artist,
Layout Designer, Vector Designer, and independent Visual QA. For an existing
design project, use Environment → Upgrade design team. This adds any missing
Image Artist / Layout Designer without deleting previous agents, and grants
the chosen QA read-only layout inspection. Start a new task to generate a
new plan with the upgraded team.

For designs with exact text, generate a clean background PNG without
lettering, then use the built-in compose_layout tool to embed it in an SVG
and place editable Unicode text layers. inspect_layout reads the actual
strings from the SVG; preview in RootWasp or export PNG/PDF with the optional
native Inkscape adapter. SVG remains editable. The compositor uses no shell
or extra external runtime; font availability and layout still need visual
review. It does not claim Adobe Illustrator native export.

Hugging Face model inspection reports disk download size separately from
estimated RAM/VRAM. The official Tongyi-MAI/Z-Image-Turbo is known to ship a
roughly 24.6 GB FP32 transformer, loaded in BF16 by our worker with
low-CPU-memory loading and model CPU offload. On a tight GPU we select
sequential CPU offload; a Z-Image CUDA OOM is retried once with it. Estimates
are not measured peak usage and do not guarantee inference success. The
completely public third-party dimitribarbot/Z-Image-Turbo-BF16 pipeline is
about 20.5 GB on disk and saves roughly 12.3 GB of download compared with the
official full checkpoint. It is not downloaded automatically; inspect it
separately. Other unknown formats remain conservatively estimated; no remote
code, authentication or cloud inference is used.


### Design retries and output paths

Design plans use canonical output paths and a task-specific deliverables
directory for new files. When a planned path is already occupied by a
different task or user file, the plan allocates a unique path without
deleting the original. Unambiguous bare filename aliases are reconciled,
and the actual final export is assigned to the dependent layout stage
rather than the background artist. The image/layout/export tools receive
the canonical assigned path for that stage, so a model cannot accidentally
save a uniquely planned image under a stray filename.

Verified partial artifacts are retained throughout the same stage, even
if the executor must produce the remaining outputs in another attempt.
A repeated image/layout/export call may reuse an unchanged own-task file
without performing inference or manufacturing a new artifact record.
Real QA revisions still require a new verified artifact; replacement is
limited to unchanged same-task tool outputs. Repeated identical missing
files or blocked tool responses stop early. The timeline distinguishes
platform retries from actual agent handoffs.

### Stage-scoped visual QA

For intermediate generated backgrounds followed by a typography/layout
step (including a Vector Designer), visual QA has a mandatory artwork-only
scope. Missing final text and typography/layout concerns are deferred;
actual image defects still block the stage. Verified artwork is not
subjected to a second, global text QA check. Final layout retains its
independent checks. Older incomplete background attempts are re-reviewed
once with the corrected scope instead of regenerating their files.

A malformed visual QA response is a reviewer error, not an artwork
defect. RootWasp retries the same image review once and then pauses with
a dedicated notice. Continue retries QA on the preserved outputs, retaining
valid reviews of earlier images and not requesting a designer revision.


### Direct design workflow and inference settings

New design projects default to direct generation: Art Director plans the
finished raster artwork, Image Artist generates it including requested
lettering, and Visual QA evaluates actual pixels including typography.
Vector Designer remains available for vector outputs. In existing projects
select Environment → Configure → Direct design, then start a **new task**.
Existing agents and saved tasks are retained; old plans are not silently
migrated. For precise editable lettering, choose Editable layout and add
the optional Layout Designer with Upgrade design team. Raster typography
can contain spelling errors; exact text is not guaranteed by any model.

System → Performance selects Maximum, Balanced (default), or Background.
The existing single-worker queue and Ollama unload before image inference
remain in place. Maximum targets 1 GiB headroom; Balanced targets 3 GiB;
Background targets 4 GiB, uses sequential CPU offload and caps image area
at 768 × 768 pixels (explicit larger requests are rejected, not resized).
These are settings for memory management, not GPU clock or utilization
limits. All modes can reach 100% GPU utilization. Task resource monitoring
also records available GPU temperature and power draw.

The official public black-forest-labs/FLUX.2-klein-4B Diffusers pipeline
is accepted by the data-only Hugging Face importer, with BF16 weights,
CPU offload, four inference steps and optional native reference conditioning.
Import from the model catalog; no automatic download, cloud inference,
remote code or ComfyUI. Compatibility estimates are not measured memory
usage. Quantized Qwen-Image support is not included in this change.

### Repairing image runtime imports

If a model installation fails while checking CLIPImageProcessor or other
Diffusers imports, update RootWasp and retry the model installation from
the model catalog. RootWasp verifies the CUDA 12.8 PyTorch/TorchVision pair,
repairs incompatible wheels and retries image-library imports in its
private environment. It does not remove existing model weights or project
files. A wheel repair can require downloading several gigabytes again.
If the retry still fails, inspect the original traceback in
`.rootwasp/image-runtime/install.log` inside the RootWasp installation.
