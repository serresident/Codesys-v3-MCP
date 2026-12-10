# Интеграция CODESYS MCP Toolkit v2.16.1

В `server/toolkit_v2161` включены выбранные ScriptEngine-модули
[johannesPettersson80/codesys-mcp-toolkit v2.16.1](https://github.com/johannesPettersson80/codesys-mcp-toolkit/tree/v2.16.1),
коммит `626f7bc92cda58ec00eed6ec70e5f2f959b88c0b`. Лицензия MIT сохранена.
Импорты изолированы внутри пакета. В адаптере трассировки добавлена проверка аргументов перед изменением проекта.

## Запуск

На инженерную станцию переносится каталог `server` целиком. Задайте одинаковое
значение `ABAK_TOOLKIT_TOKEN` в окружении процессов Abak.IDE и MCP-сервера.
Запустите `codesys_bridge_server.py` в Abak.IDE. На клиенте установите зависимости
из `requirements.txt` и запустите `mcp_server/abak_mcp_server.py`. Значения
`ABAK_BRIDGE_HOST` и `ABAK_BRIDGE_PORT` задают адрес по умолчанию, в том числе для панели.

Если токен настроен на станции, он обязателен для всех команд, кроме запроса
статуса. Обновлённые CLI, GUI и MCP передают его из окружения. TCP использует
обычный HTTP, поэтому для удалённой работы нужен доверенный сегмент или защищённый
туннель. Без токена новые операции Toolkit отключены.

## Примеры вызова abak_toolkit

| Операция | arguments |
|---|---|
| Диагностика сборки | `{"operation":"build","arguments":{"check_all":true}}` |
| Сигнатура блока | `{"operation":"library_signatures","arguments":{"names":["TON"]}}` |
| Ссылки на символ | `{"operation":"cross_references","arguments":{"name":"PLC_PRG","kind":"pou"}}` |
| Трасса | `{"operation":"trace_setup","arguments":{"name":"Sequence511","buffer_size":1000,"diagrams":[{"name":"Steps","variables":[{"name":"PLC_PRG.uiStep","type":"STEPS"}]}]}}` |
| Запуск симуляции | `{"operation":"sim_start","arguments":{"run":false}}` |
| Пошаговый тест | `{"operation":"sim_test","arguments":{"steps":[{"cycles":1,"expect":{"PLC_PRG.uiStep":"0"}}]}}` |
| Завершение симуляции | `{"operation":"sim_stop"}` |

Для примеров подставьте фактические пути переменных из дерева приложения.
`trace_setup` вызывается до запуска симуляции. `trace_record` принимает
`name`, `ms` и `path` на инженерной станции. `in_place: true` сохраняет
существующий объект трассы. `sim_test` сравнивает точные строковые представления
значений, возвращаемые CODESYS. Операции симуляции и отладки проверяют выбранное
приложение и режим симуляции. Документация upstream описывает параметры операций,
а пакет `server/toolkit_v2161` содержит обработчики с именами полей протокола.

Панель дерева открывается инструментом `abak_open_panel` в клиенте с поддержкой MCP Apps.
Для браузера запустите `python mcp_server/abak_mcp_server.py --panel` и откройте
`http://127.0.0.1:8765/`.
В MCP-панели можно принять текущий текст объекта за базу, открыть diff и
восстановить текст в офлайн-приложении. База хранится в памяти MCP-процесса.

## Графические POU и предпросмотр переименований

Установите Node.js 20 или новее и выполните на клиенте:

```powershell
npm --prefix common/graphical ci
npm --prefix common/graphical run build
```

`abak_create_graphical` преобразует структурированное описание LD/FBD/CFC/SFC
в PLCopen XML и создаёт новый POU в проекте. `abak_read_graphical` выполняет
обратное преобразование. Исходники конвертера происходят из того же релиза Toolkit.
`abak_rename_preview` рассчитывает пакет переименований с учётом ссылок,
I/O и событий задач. Он обращается к явно указанному порту моста.

## Статус

Требуется проверка отражения .NET, импорта PLCopen XML, трассировки, компиляции
и симуляции на версии Abak.IDE инженерной станции. Применение пакетных
переименований с откатом после сборки пока не подключено. Ревью охватывает
текст одного объекта и действует в пределах текущего MCP-процесса.
