# Протокол обсуждения: Анализ codesys-mcp-toolkit и проектирование гибридной архитектуры

- **Дата**: 23 ноября 2026 г.
- **Проект**: `abak-ide-bridge`
- **Ветка**: `feat/hybrid-toolkit-live-panel`
- **Технический проект**: [design_draft.md](file:///c:/Users/adm/projects/PLC/abak-ide-bridge/design_draft.md)

---

## Краткое резюме сессии
1. **Анализ репозитория `johannesPettersson80/codesys-mcp-toolkit` (v2.12.3)**:
   - Исследованы новые возможности тулкита: интерактивная Live Panel (MCP Apps), рефлексия .NET для чтения сигнатур библиотек (`LanguageModelMgr`), поиск ссылок (`CrossReferenceService`), пошаговая отладка (`BreakpointManager`), генерация графических языков LD/FBD/SFC через PLCopenXML, детерминированные тесты `codesys_sim_test`.
2. **Сравнение и стратегическое решение**:
   - Тулкит Петерсона не может заменить `abak-ide-bridge`, так как заблокирован на симуляцию (не работает с реальным ПЛК) и локальный IPC на одной машине.
   - Принято решение создать гибрид: сохранить распределённый TCP-мост к реальному ПЛК, внедрив передовые возможности тулкита Петерсона.
3. **Принятые архитектурные решения**:
   - **Live Panel**: Native Python MCP App (`ui://abak/sim-panel.html`) без Node.js-зависимостей.
   - **Графические языки**: Декларативный JSON AST <-> PLCopenXML (двусторонняя трансляция в Python).
   - **Серверная часть**: Монолитный апгрейд `server/codesys_bridge_server.py` со всеми рефлексиями .NET.
   - **Безопасность**: Запрет отладочных остановов и пошаговых циклов на реальном оборудовании.

---

## Полный протокол диалога

### 👤 Пользователь (2026-11-23 05:28:16)

https://github.com/johannesPettersson80/codesys-mcp-toolkit репозитарий обновился изучи насколько полезыне функции повяилис и доработки   для переиспользования в нашем проекте

---

### 🤖 Antigravity (2026-11-23 05:31:41)

Репозиторий **`johannesPettersson80/codesys-mcp-toolkit`** получил масштабное развитие (актуальная версия **v2.12.3** от 21 ноября 2026 года). Проект вырос из базового скрипта чтения/записи ST в промышленный тулкит для полного жизненного цикла разработки, отладки, симуляции, генерации графических языков (LD/FBD/SFC) и HMI в CODESYS V3.5 (включая Schneider Machine Expert).

Ниже проведён подробный технический разбор добавленных функций, скрытых механизмов CODESYS ScriptEngine и оценка того, **что и как целесообразно переиспользовать в нашем проекте `abak-ide-bridge`**.

---

### 1. Архитектурное сравнение с нашим проектом

| Параметр | Наш проект (`abak-ide-bridge`) | `codesys-mcp-toolkit` (v2.12.3) |
| :--- | :--- | :--- |
| **Сетевая топология** | **Распределённая (LAN/WAN)**: Инженерный ПК (`192.168.1.100`), хост разработчика (`192.168.1.50`), целевой ПЛК (`192.168.1.200`). | **Локальная**: Node.js MCP-клиент и CODESYS на одной машине через файловую очередь `requests/` / `results/`. |
| **Целевой контроллер** | **Реальный ПЛК** (Abak / Wiren Board) + Simulation. Поддерживает `abak_online_login` на реальное железо. | **Исключительно Simulation**. Защита от подключения к реальному оборудованию («Never touches a real controller»). |
| **Стек** | Python 3 (клиент, MCP) + IronPython 2.7 (.NET Windows Forms Timer, TCP-сервер 11888). | TypeScript/Node.js (MCP, Web HMI) + IronPython 2.7 (`watcher/*.py`). |
| **Интерфейс MCP** | Набор узких гранулярных инструментов (`abak_status`, `abak_map_io`, `abak_build_project` и др.). | Единый инструмент `codesys` с параметром `action` (более 40 экшенов) + поддержка `batch` (до 50 команд в одном вызове). |

---

### 2. Ключевые новые функции `codesys-mcp-toolkit`, представляющие максимальную ценность

#### А. Доступ к скрытым сервисам ядра CODESYS через .NET Reflection (`mcp_lang.py`, `mcp_debug.py`)
В стандартном API `scriptengine` многих методов нет, однако автор toolkit обращается к внутренним интерфейсам среды через `System.AppDomain`:
1. **`LanguageModelMgr.FindSignaturesByName`** (`_3S.CoDeSys.VisualEditor.APEnvironment`):
   - Позволяет извлекать сигнатуры (типы, входы, выходы, методы, свойства) **скомпилированных библиотек (`*.compiled-library`)**. Стандартный ScriptEngine не даёт читать код таких библиотек.
2. **`CrossReferenceService` (`find_references`, `rename_symbol`)**:
   - Полноценный поиск перекрёстных ссылок (где переменная читается, пишется, вызывается) с точностью до строки и столбца.
   - Безопасное пакетное переименование переменных и POU во всём проекте на основе графа ссылок.
3. **`BreakpointManager` (`mcp_debug.py`)**:
   - Точки останова в коде (`op_debug_set`), шаги (`StepOver`, `StepInto`, `StepOut`), стек вызовов (`GetCallstack`).
   - **Data Breakpoints (`CreateDataBreakpoint`)**: останов симуляции при изменении значения переменной по условию.

#### Б. Тестовый фреймворк и симуляция (`codesys_sim_test`, `codesys_sim_cycle`)
- Детерминированное пошаговое выполнение: `codesys_sim_cycle` выполняет ровно $N$ циклов ПЛК (без джиттера реального времени).
- `codesys_sim_test`: приём сценариев тестирования в виде декларативного JSON (запись/форсирование входов $\rightarrow$ прогон $N$ циклов $\rightarrow$ ассерты выходных переменных с допуском `tolerance`).
- Возврат отчёта Pass/Fail с фактическими значениями несовпавших переменных.

#### В. Поддержка графических языков: LD, FBD, SFC, CFC (`src/codesys/graphical.ts`, `graphical-read.ts`)
- ScriptEngine не имеет развитого API для построения релейных схем (LD) или шаговых диаграмм (SFC).
- **Решение в toolkit**: декларативное JSON-описание цепей (`ladderSchema`, `fbdSchema`, `sfcSchema` с `entry`/`exit` действиями) компилируется в **PLCopenXML** и импортируется в проект через `project.import_xml()`.
- Обратный разбор: экспорт в PLCopenXML и парсинг в JSON-дерево для LLM.

#### Г. Трюк полной компиляции проекта («Link Always»)
- В CODESYS компилятор по умолчанию игнорирует POU, не вызванные из задач (`TaskConfiguration`). Если агент создал новый блок, компилятор не проверит в нём синтаксические ошибки, пока блок не будет инстанцирован.
- В `mcp_ops.op_build`: toolkit временно проставляет свойство `link_always = True` на все POU/GVL/DUT перед компиляцией, собирает проект, перехватывает все ошибки компилятора, а затем возвращает флаги обратно.

#### Д. Управление библиотеками и версионирование (`pin_library`, `find_library`)
- `pin_library`: фиксация библиотек с плавающей версией `*` на конкретную установленную версию или явное перенаправление плейсхолдеров (`#Standard`). Предотвращает ошибки сборки при переносе проекта между разными версиями CODESYS/Abak.IDE.
- Поиск по репозиторию библиотек CODESYS.

#### Е. Генерация и мониторинг журналов аварий (`mcp_alarms.py`)
- Чтение конфигурации тревог (`Alarm Configuration`).
- Квитирование/подтверждение тревог из кода (`alarm_acknowledge`).
- Автоматическая кодогенерация кольцевого буфера истории аварий в коде ПЛК: генерируются `ST_AlarmEvent`, `GVL_AlarmHistory` (RETAIN), функция `F_AlarmHistoryAdd` и `PRG_AlarmHistory`, сохраняющая метки времени `m_liTimestampLast`.

#### Ж. Генерация HMI и экспорт P&ID схем
- Построение экранов визуализации CODESYS (`Visu_*`) пачками за одну транзакцию (ускорение в 4–10 раз по сравнению с поэлементным добавлением).
- Экспорт технологических схем в векторный P&ID (PDF/SVG/PNG) по стандартам ISO 10628-2 и ISA-5.1.

#### З. Защита от зависаний и таймаутов клиента
- Если операция (например, экспорт HMI или компиляция) длится более 50 секунд, сервер отдаёт промежуточный статус `still_running`, не давая Claude Desktop / клиенту оборвать соединение по 60-секундному таймауту, после чего результат забирается вызовом `action: result`.
- Обработка закрытия окна CODESYS в режиме `--show-window` без зависания IronPython-цикла.

---

### 3. Что рекомендуется перенести в `abak-ide-bridge`

Для нашего проекта наибольшую практическую отдачу дадут следующие доработки:

1. **Интеграция проверок `link_always` при сборке (`abak_build_project`)**:
   - Внедрить в `action_compile` в `server/codesys_bridge_server.py` простановку `link_always`, чтобы AI-ассистент получал ошибки компиляции во вновь создаваемых блоках до привязки к `MainTask`.
2. **Перенос механизма сигнатур скомпилированных библиотек (`mcp_lang.py`)**:
   - Внедрить вызов `LanguageModelMgr.FindSignaturesByName` через рефлексию в `codesys_bridge_server.py`. Это позволит ассистенту видеть API закрытых библиотек Abak (модули ввода-вывода, протоколы).
3. **Реализация симуляционных тестов (`codesys_sim_test`)**:
   - Портировать пошаговое выполнение циклов (`single_cycle`) и проверку условий для автоматического регрессионного тестирования прикладных алгоритмов.
4. **Генератор LD/FBD/SFC через PLCopenXML**:
   - Добавить в Python-клиент/MCP функции генерации PLCopenXML из словарей Python, используя схемы контактов и катушек для трансляции в `abak_import_plcopen_xml`.
5. **Фиксация библиотек (`pin_library`)**:
   - Добавить экшен для проверки и закрепления точных версий библиотек Abak/CODESYS во избежание сбоев сборки на инженерных станциях.

---

### 👤 Пользователь (2026-11-23 05:38:18)

идея живой панели тожемне нравится в целом пока не понимаю насколько наше решение имеет смысл или стоит просто использовать новую версию петерсона и бросать нашу

---

### 🤖 Antigravity (2026-11-23 05:38:34)

Бросать своё решение и полностью переходить на `codesys-mcp-toolkit` **нельзя**, потому что у проектов принципиально разные зоны применения. Однако использовать архитектуру и наработки Петерсона как донора фич — **крайне выгодно**.

---

### Почему тулкит Петерсона не заменит наш проект

1. **Жёсткий запрет на работу с реальным ПЛК**
   * В коде Петерсона заложена фундаментальная защита: *«Never touches a real controller. The only online connection is to CODESYS's own simulation»*. Все онлайн-функции проверяют флаг симуляции и падают при попытке выйти на физический контроллер.
   * Наш `abak-ide-bridge` создавался для работы с **реальным железом**: контроллеры Абак и Wiren Board (`192.168.1.200`, `10.10.10.234`), логин через CODESYS Gateway с онлайн-изменениями (`abak_online_login: Try/Force`), привязка физических корзин I/O (`abak_map_io`) и работа с промышленными протоколами.

2. **Топология сети (локальный процесс vs удалённая станция)**
   * Тулкит Петерсона рассчитан строго на запуск на **одном локальном компьютере**: процесс MCP-сервера сам спавнит локальный `CODESYS.exe` через `--noUI` и общается с ним через файлы на локальном диске (`requests/<id>.json`).
   * В промышленной практике Abak.IDE часто развёрнута на отдельной инженерной станции в технологической сети (`192.168.1.100`), а ИИ-ассистент или разработчик работает с другой машины (`192.168.1.50`). Наш TCP-мост (порт 11888) изначально спроектирован под эту сеть.

3. **Специфика Abak.IDE**
   * Abak.IDE — это OEM-сборка CODESYS со своими таргетами, преднастроенными библиотеками и прошивками. Запуск через generic-обвязку Node.js потребует постоянного подсовывания специфичных бинарников и параметров запуска.

---

### В чём тулкит Петерсона превосходит наше решение

1. **Живая интерактивная панель (MCP Apps / Live Panel)**
   * `open_sim_panel` использует стандарт расширений MCP (`@modelcontextprotocol/ext-apps`), рендеря прямо внутри чата интерактивный HTML-виджет (`sim-panel.html`).
   * В нём в реальном времени отображается дерево проекта, подсветка diff (что ИИ изменил, что добавил), ошибки компилятора и кнопки Accept / Revert.

2. **Доступ к закрытым скомпилированным библиотекам (`LanguageModelMgr`)**
   * В `abak-ide-bridge` мы не можем видеть интерфейсы библиотек, если они поставляются в виде `.compiled-library` (а именно так поставляется большинство библиотек модулей Абак).
   * Петерсон через внутренний .NET CLR интерфейс `LanguageModelMgr` достаёт полные сигнатуры методов, входов и выходов даже из бинарных библиотек.

3. **Поддержка графических языков (LD, FBD, SFC)**
   * Наш мост работает только со Structured Text (ST).
   * Петерсон транслирует структурированный JSON (схемы контактов, катушек, цепочек SFC с шагами) в валидный **PLCopenXML**, который CODESYS нативно импортирует.

4. **Встроенный юнит-тестинг логики (`codesys_sim_test`)**
   * Возможность передать сценарий: выставить входы $\rightarrow$ промотать ровно $N$ циклов задач $\rightarrow$ проверить выходные переменные с выдачей отчёта Pass/Fail.

5. **Полноценная отладка через `BreakpointManager`**
   * Точки останова, трассировка шагов, снятие стека вызовов и Data Breakpoints (останов при записи переменной).

---

### Оптимальная стратегия: как извлечь максимум

Рекомендуется гибридный подход:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                       СТРАТЕГИЯ ИНТЕГРАЦИИ (ГИБРИД)                         │
├─────────────────────────────────────────┬───────────────────────────────────┤
│    ИЗОЛИРОВАННАЯ ПЕСОЧНИЦА (ПЕТЕРСОН)   │   ПРОМЫШЛЕННЫЙ МОСТ (НАШ ПРОЕКТ)  │
│    (codesys-mcp-toolkit)                │   (abak-ide-bridge)               │
├─────────────────────────────────────────┼───────────────────────────────────┤
│ • Быстрое прототипирование логики       │ • Работа с удалённой станцией     │
│ • Генерация графических схем (LD, SFC)  │ • Прошивка реального ПЛК Абак     │
│ • Юнит-тесты алгоритмов в чистой        │ • Онлайн-мониторинг реальных      │
│   симуляции с живой панелью             │   датчиков и сигналов             │
│ • Построение HMI и P&ID схем            │ • Аппаратное сопоставление корзин │
└─────────────────────────────────────────┴───────────────────────────────────┘
                                   │
                                   ▼
         Портирование лучших IronPython-модулей Петерсона
         (сигнатуры библиотек, cross-ref, link_always)
         прямо в наш codesys_bridge_server.py
```

1. **Не выбрасывать `abak-ide-bridge`**: он остаётся главным шлюзом к реальному стенду, оборудованию Абак и удалённой сети.
2. **Перенести из тулкита в наш `codesys_bridge_server.py` проверенные функции**:
   - `mcp_lang.py` (извлечение сигнатур скомпилированных библиотек Абак и перекрёстные ссылки);
   - Алгоритм временного включения `link_always` при компиляции (чтобы отлавливать ошибки в новых блоках до их вызова в задаче);
   - Экшен пакетного тестирования по циклам (`sim_test`).
3. **Реализовать живую панель в нашем стеке**:
   - Панель Петерсона — это один статический файл `sim-panel.html`, взаимодействующий по JSON с состоянием сессии.
   - Мы можем подключить аналогичный UI-виджет к `abak_mcp_server.py`, отдавая его в чат Antigravity или открывая локально в браузере с живыми данными реального контроллера.
4. **Держать toolkit Петерсона как инструмент ранней разработки**:
   - Когда требуется с нуля сгенерировать сложный технологический узел, протестировать его в симуляции и нарисовать HMI — можно использовать локальный `codesys-mcp-toolkit`, а готовый код экспортировать в репозиторий `abak-ide-bridge` для развёртывания на объекте.

---

### 👤 Пользователь (2026-11-23 06:39:04)

мне его идея лайв пнели нарвится давай возьмем ее , сделай форк  нашего проекта будем пробовать гибрид
делаем это 
А. Доступ к скрытым сервисам ядра CODESYS через .NET Reflection (mcp_lang.py, mcp_debug.py)

В стандартном API scriptengine многих методов нет, однако автор toolkit обращается к внутренним интерфейсам среды через System.AppDomain:

LanguageModelMgr.FindSignaturesByName (_3S.CoDeSys.VisualEditor.APEnvironment):
Позволяет извлекать сигнатуры (типы, входы, выходы, методы, свойства) скомпилированных библиотек (*.compiled-library). Стандартный ScriptEngine не даёт читать код таких библиотек.
CrossReferenceService (find_references, rename_symbol):
Полноценный поиск перекрёстных ссылок (где переменная читается, пишется, вызывается) с точностью до строки и столбца.
Безопасное пакетное переименование переменных и POU во всём проекте на основе графа ссылок.
BreakpointManager (mcp_debug.py):
Точки останова в коде (op_debug_set), шаги (StepOver, StepInto, StepOut), стек вызовов (GetCallstack).
Data Breakpoints (CreateDataBreakpoint): останов симуляции при изменении значения переменной по условию.
В чём тулкит Петерсона превосходит наше решение

Живая интерактивная панель (MCP Apps / Live Panel)

open_sim_panel использует стандарт расширений MCP (@modelcontextprotocol/ext-apps), рендеря прямо внутри чата интерактивный HTML-виджет (sim-panel.html).
В нём в реальном времени отображается дерево проекта, подсветка diff (что ИИ изменил, что добавил), ошибки компилятора и кнопки Accept / Revert.

Доступ к закрытым скомпилированным библиотекам (LanguageModelMgr)

В abak-ide-bridge мы не можем видеть интерфейсы библиотек, если они поставляются в виде .compiled-library (а именно так поставляется большинство библиотек модулей Абак).
Петерсон через внутренний .NET CLR интерфейс LanguageModelMgr достаёт полные сигнатуры методов, входов и выходов даже из бинарных библиотек.

Поддержка графических языков (LD, FBD, SFC)

Наш мост работает только со Structured Text (ST).
Петерсон транслирует структурированный JSON (схемы контактов, катушек, цепочек SFC с шагами) в валидный PLCopenXML, который CODESYS нативно импортирует.

Встроенный юнит-тестинг логики (codesys_sim_test)

Возможность передать сценарий: выставить входы 
→
→ промотать ровно 
𝑁
N циклов задач 
→
→ проверить выходные переменные с выдачей отчёта Pass/Fail.

Полноценная отладка через BreakpointManager

Точки останова, трассировка шагов, снятие стека вызовов и Data Breakpoints (останов при записи переменной). и это 

    /

---

> ❓ **Архитектурный вопрос**: *Which runtime architecture should serve the Live Panel and orchestrate the hybrid tools?*
>   - **Вариант 1**: Native Python MCP App: Serve the Live Panel directly from Python abak_mcp_server.py via standard MCP UI resource protocol, connecting to codesys_bridge_server.py over TCP.
>   - **Вариант 2**: Node.js MCP Proxy Layer: Use Pettersson's TypeScript/Node MCP server as the frontend for the Live Panel and adapt its internal driver to communicate with codesys_bridge_server.py over TCP.
>   - **Вариант 3**: Dual-Runtime Sidecar: Run our Python bridge for remote/physical PLC tasks alongside Pettersson's local Node.js toolkit for simulation-only tasks and Live Panel.

---

> ✅ **Решение пользователя**: **Native Python MCP App: Serve the Live Panel directly from Python abak_mcp_server.py via standard MCP UI resource protocol, connecting to codesys_bridge_server.py over TCP.**

---

> ❓ **Архитектурный вопрос**: *How should graphical language objects (LD, FBD, SFC) be modeled and exchanged between AI, Live Panel, and CODESYS?*
>   - **Вариант 1**: Declarative JSON AST with PLCopenXML Converter: LLMs and UI work with clean JSON schemas (rungs, logic gates, SFC steps); Python converts to/from PLCopenXML for CODESYS.
>   - **Вариант 2**: Raw PLCopenXML Exchange: LLMs and tools directly generate and parse raw PLCopenXML strings, passing them straight to project.import_xml.
>   - **Вариант 3**: Text-Only Polyfill: Convert graphical logic into Structured Text with metadata pragmas/comments, without native CODESYS graphical object creation.

---

> ✅ **Решение пользователя**: **Declarative JSON AST with PLCopenXML Converter: LLMs and UI work with clean JSON schemas (rungs, logic gates, SFC steps); Python converts to/from PLCopenXML for CODESYS.**

---

> ❓ **Архитектурный вопрос**: *How should the enhanced server handlers be packaged and integrated with the existing codesys_bridge_server.py?*
>   - **Вариант 1**: Modular Extension Architecture: Keep core codesys_bridge_server.py lightweight and dynamically import ext_*.py modules with graceful fallback if specific .NET assemblies are absent.
>   - **Вариант 2**: Unified Monolithic Rewrite: Consolidate all reflection, debug, and simulation handlers directly into codesys_bridge_server.py as a single all-in-one script.
>   - **Вариант 3**: Versioned Dispatcher: Maintain parallel v1 and v2 action dispatchers inside the server with explicit protocol version negotiation.

---

> ✅ **Решение пользователя**: **Unified Monolithic Rewrite: Consolidate all reflection, debug, and simulation handlers directly into codesys_bridge_server.py as a single all-in-one script.**

---

> ❓ **Архитектурный вопрос**: *How should safety guards protect physical production PLCs against halting and simulation-only commands?*
>   - **Вариант 1**: Runtime Mode Gatekeeper: Hard refusal of all breakpoint, step, and cycle-simulation actions whenever connected to a physical PLC (allowed only when online.simulation is True).
>   - **Вариант 2**: Explicit Confirmation Token: Allow advanced debug actions on physical targets only if the request includes an explicit confirm_hardware_halt=True flag.
>   - **Вариант 3**: Unrestricted Access with Audit Logging: Allow all actions across both simulation and physical targets while recording warnings in the server log.

---

### 👤 Пользователь (2026-11-23 13:52:09)

че как

---

### 🤖 Antigravity (2026-11-23 13:52:39)

Всё готово к реализации. Вот текущий статус:

1. **Создана ветка разработки**: [`feat/hybrid-toolkit-live-panel`](file:///c:/Users/adm/projects/PLC/abak-ide-bridge/).
2. **Сформирован полный технический проект**: [`design_draft.md`](file:///c:/Users/adm/projects/PLC/abak-ide-bridge/design_draft.md), в котором зафиксированы все ключевые решения:
   - **Архитектура Live Panel**: Нативный Python MCP App (`abak_mcp_server.py`) отдаёт интерфейс живой панели (`ui://abak/sim-panel.html` с локальным веб-фоллбэком) и связывается с сервером по нашему TCP-протоколу (порт 11888).
   - **Графические языки (LD, FBD, SFC)**: ИИ работает с понятными JSON-структурами (цепи, контакты, катушки, шаги SFC), а Python-слой компилирует их в стандартный **PLCopenXML** для нативного импорта в проект.
   - **Серверная часть**: Монолитное расширение `codesys_bridge_server.py` с интеграцией .NET Reflection (`LanguageModelMgr` для чтения сигнатур закрытых `.compiled-library` библиотек Абак, `CrossReferenceService` для безопасного рефакторинга, `BreakpointManager` и детерминированный запуск циклов `sim_test`).
   - **Компиляция**: Временная простановка `link_always = True` при сборке, чтобы компилятор ловил синтаксические ошибки во вновь созданных POU до привязки к `MainTask`.
   - **Промышленная безопасность**: Жёсткий гейткипер, блокирующий команды останова и пошагового прогона (`debug_*`, `sim_cycle`) на реальном контроллере — они разрешены строго при `online.simulation == True`.

---

### План реализации:

* **Шаг 1**: Расширение `server/codesys_bridge_server.py` (порты рефлексии .NET, `link_always`, `BreakpointManager`, симуляционные тесты).
* **Шаг 2**: Создание модуля `common/graphical.py` (двусторонний транслятор JSON AST $\leftrightarrow$ PLCopenXML для Ladder и SFC).
* **Шаг 3**: Интеграция Live Panel (`sim-panel.html`) в `mcp_server/abak_mcp_server.py` с поддержкой diff, дерева проекта и ревью изменений.

Приступаем к **Шагу 1**?

---

### 👤 Пользователь (2026-11-23 16:46:58)

ЭКПОРТИРУЙ ЧАТ В ПАПКУ ДОКУМЕНТОВ ПРОЕКТА

