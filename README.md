# Стенограф

Версия **1.0.2**.

Локальная расшифровка встреч, интервью и других записей на русском и английском языках. GigaAM v4 распознаёт речь и ставит метки слов. Sherpa-ONNX разделяет голоса. Приложение объединяет текст в реплики, выделяет темы по смене словаря и паузам и позволяет перейти к нужному месту в записи.

![Главное окно приложения](docs/images/Screen0.png)

## Запуск

Для запуска на Debian или Ubuntu понадобится Docker с Compose v2. Выполните команды из каталога проекта.

```bash
cp .env.example .env
docker compose up -d --build
```

По умолчанию страница доступна на http://localhost:8080. Для другого порта укажите его в `SCRIBE_PORT` в файле `.env`. Пустое значение `SCRIBE_PORT=` поручает Docker выбрать свободный порт. Команда `docker compose port scribe 8080` покажет назначенный адрес.

Для первого входа используйте имя `admin` и пароль `admin`. Приложение потребует сменить пароль до открытия записей. При первом запуске с доступом по сети можно заранее задать свой начальный пароль в `SCRIBE_INITIAL_ADMIN_PASSWORD`.

При первой расшифровке приложение само скачает модели. Для сборки, первой загрузки моделей и получения записей по ссылке нужен интернет. Распознавание, разделение голосов и ответы по записи выполняются на вашем сервере.

## Учётные записи

Пользователь регистрируется по имени и паролю и может сразу войти. В истории он видит только свои записи. Администратор видит записи всех пользователей и имя владельца. После обновления записи из прежней базы доступны администратору.

В разделе **Пользователи и пароли** администратор может блокировать, разблокировать и удалять учётные записи. Блокировка завершает все сеансы пользователя. При удалении приложение сразу закрывает доступ, затем удаляет файлы, стенограммы и переписку. Если идёт обработка записи, файлы удаляются после завершения операции.

В этом же разделе задаются минимальная и максимальная длина пароля и требования к заглавным и строчным буквам, цифрам и специальным знакам. Новые требования применяются при регистрации и смене пароля.

## Работа с записью

1. Выберите файл с компьютера или вставьте прямую общедоступную ссылку на аудио либо видео.
2. Дождитесь окончания загрузки и нажмите **Запустить транскрибацию**. На странице видны этап, время начала и время завершения.
3. Кнопка **Остановить транскрибацию** снимает запись с очереди или прерывает обработку. Исходный файл сохраняется. Кнопка **Повторить транскрибацию** запускает обработку с начала.
4. Нажмите на время рядом с репликой или темой, чтобы перейти к этому месту. Фильтр участников помогает найти реплики одного человека. Номера участников определяются по голосам в пределах одной записи.
5. Откройте сохранённую запись в истории. Кнопка **Удалить запись** удаляет исходный файл, копию для просмотра, стенограмму и переписку.

![Автоматическая загрузка LLM-модели GigaAM v4 в Стенограф](docs/images/Screen1.png)

![Процесс транскрибации](docs/images/Screen2.png)

![Результат транскрибации](docs/images/Screen3.png)

## Настройки

Ограничения задаются в `.env`. После изменения запустите `docker compose up -d`.

| Переменная | Назначение |
|---|---|
| `ALLOWED_EXTENSIONS` | Разрешённые расширения через запятую. Поддерживаемые форматы перечислены в `.env.example`. |
| `MAX_UPLOAD_MB` | Предел размера файла в МБ, по умолчанию 2048. |
| `MAX_DURATION_MIN` | Предел длительности записи в минутах, по умолчанию 180. |
| `MODEL_THREADS` | Число потоков процессора, по умолчанию 4. |
| `SCRIBE_BIND` | Адрес сервера Docker, на котором доступно приложение. По умолчанию `127.0.0.1`. |
| `SCRIBE_PORT` | Порт на сервере Docker. По умолчанию 8080. Пустое значение включает автоматический выбор. |
| `SCRIBE_HOSTS` | Разрешённые имена и адреса из заголовка `Host`, без схемы и порта, через запятую. |
| `SCRIBE_INITIAL_ADMIN_PASSWORD` | Начальный пароль администратора. Используется при создании учётной записи `admin`. |
| `CHAT_ENABLED`, `CHAT_MODEL` | Включение вопросов по записи и выбор локальной текстовой модели. |

По умолчанию страница доступна с компьютера, на котором работает Docker.

## Доступ через nginx на другом сервере

На сервере приложения задайте в `.env` частный адрес, доступный серверу nginx, фиксированный свободный порт и имя, по которому пользователи будут открывать страницу. Подставьте свои значения и примените настройки командой `docker compose up -d`.

```dotenv
SCRIBE_BIND=10.10.0.20
SCRIBE_PORT=9080
SCRIBE_HOSTS=localhost,127.0.0.1,scribe.example.com
```

Для порта 9080 разрешите вход от сервера nginx в частной сети или VPN. Если приложение остаётся на `127.0.0.1`, нужен туннель до этого адреса на сервере приложения. Пример команды, которую можно выполнить на сервере nginx, — `ssh -NT -L 127.0.0.1:19080:127.0.0.1:9080 user@scribe-server`. Тогда в `proxy_pass` укажите `http://127.0.0.1:19080`.

Добавьте этот блок в настройки на сервере nginx.

```nginx
server {
    listen 80;
    server_name scribe.example.com;

    client_max_body_size 2048m;

    location / {
        proxy_pass http://10.10.0.20:9080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_http_version 1.0;
        proxy_request_buffering off;
        proxy_buffering off;
        proxy_cache off;
    }
}
```

Для HTTPS используйте `listen 443 ssl;` вместо `listen 80;` и добавьте в тот же блок `ssl_certificate` и `ssl_certificate_key` с путями к сертификату домена и ключу. Версия HTTP в `proxy_http_version` относится к соединению между nginx и приложением. Она позволяет приложению получать размер файла и при загрузках, где браузер передаёт тело запроса частями.

Если приложение должно открываться по адресу вида `https://example.com/scribe/`, добавьте `example.com` в `SCRIBE_HOSTS`, замените `location /` на `location /scribe/` и добавьте косую черту в конце адреса приложения в `proxy_pass`. nginx уберёт начальный путь при передаче запроса.

Укажите в `client_max_body_size` тот же предел, что и в `MAX_UPLOAD_MB`, например `2048m` для 2048 МБ. Проверьте конфигурацию командой `nginx -t` и примените её командой `nginx -s reload`. [Настройки передачи запросов в nginx](https://nginx.org/en/docs/http/ngx_http_proxy_module.html).

## Вопросы по записи

Ollama входит в состав проекта как отдельная служба Docker Compose. В каталоге проекта на сервере укажите в `.env`:

```dotenv
CHAT_ENABLED=true
CHAT_MODEL=qwen2.5:7b
```

```bash
docker compose --profile chat up -d --build
docker compose --profile chat ps
docker compose --profile chat exec ollama ollama pull qwen2.5:7b
```

В списке служб должны работать `scribe` и `ollama`. Команда `pull` заранее скачивает модель и показывает ход загрузки. Если пропустить её, приложение попытается скачать модель при первом вопросе. Если задана другая модель, подставьте значение `CHAT_MODEL` и в команду `pull`.

Приложение обращается к Ollama по адресу `http://ollama:11434` внутри сети Docker. Публиковать этот порт или настраивать для него nginx не требуется. При последующих обновлениях запускайте Compose с `--profile chat`.

Если появляется сообщение о недоступности модели, проверьте связь из контейнера приложения и журнал обеих служб:

```bash
docker compose exec scribe python -c "import urllib.request; print(urllib.request.urlopen('http://ollama:11434/api/tags', timeout=5).read().decode())"
docker compose --profile chat logs --tail=80 ollama scribe
```

Если проверка вернула список моделей, связь работает. Проверьте, есть ли в списке модель из `CHAT_MODEL`. Если модель есть и ошибка повторяется, в журнале Ollama ищите ошибку загрузки модели или нехватку памяти.

В поле под стенограммой можно написать «Составь паспорт проекта. Укажи цель, участников, сроки, риски и открытые вопросы». Длинные стенограммы приложение разбирает частями, затем готовит общий ответ. [Документация Ollama для Docker](https://docs.ollama.com/docker).

## Хранение

В томе `records` находятся база SQLite и папки записей с датой и временем загрузки по UTC. В каждой папке лежат исходный файл, копия для просмотра и стенограмма с метками слов и тем. Время в браузере показано в часовом поясе пользователя. Модели хранятся в томах `models` и `language-models`. Остановка контейнеров сохраняет тома.

Если обработка завершилась ошибкой, подробности доступны по команде `docker compose logs scribe`.

## Используемые компоненты

- **GigaAM v4** от команды GigaChat (Сбер) переводит русскую и английскую речь в текст, расставляет знаки препинания и отмечает время произнесения слов. Код и веса модели опубликованы под лицензией MIT. [Команда Сбера](https://github.com/salute-developers), [репозиторий GigaAM](https://github.com/salute-developers/GigaAM), [лицензия кода](https://github.com/salute-developers/GigaAM/blob/e9bbf2e773eedd217c6f0d3b89b9728c41332b7d/LICENSE), [репозиторий модели](https://huggingface.co/ai-sage/GigaAM-v4).
- **Sherpa-ONNX** от команды k2-fsa определяет, когда меняется говорящий, и объединяет реплики одного человека по голосу. Библиотека распространяется под Apache 2.0. [Команда k2-fsa](https://github.com/k2-fsa), [репозиторий Sherpa-ONNX](https://github.com/k2-fsa/sherpa-onnx), [лицензия](https://github.com/k2-fsa/sherpa-onnx/blob/v1.13.8/LICENSE).
  - **pyannote/segmentation-3.0** от команды pyannote определяет участки речи и отмечает, где говорят одновременно несколько человек. Веса модели распространяются под MIT. [Команда pyannote](https://github.com/pyannote), [репозиторий pyannote.audio](https://github.com/pyannote/pyannote-audio), [репозиторий модели и лицензия](https://huggingface.co/pyannote/segmentation-3.0).
  - **ERes2Net** от команды 3D-Speaker (ModelScope) сравнивает голоса, чтобы реплики одного участника получили общий номер. Код и веса используемой модели распространяются под Apache 2.0. [Команда ModelScope](https://github.com/modelscope), [репозиторий 3D-Speaker](https://github.com/modelscope/3D-Speaker), [репозиторий модели](https://www.modelscope.cn/models/iic/speech_eres2net_base_sv_zh-cn_3dspeaker_16k), [уточнение о лицензии весов](https://github.com/modelscope/3D-Speaker/issues/268).
- **PyTorch и TorchAudio** от команды PyTorch обеспечивают работу GigaAM на процессоре и подготовку звука для распознавания. PyTorch распространяется под BSD-3-Clause, TorchAudio — под BSD-2-Clause. [Команда PyTorch](https://github.com/pytorch), [репозиторий PyTorch](https://github.com/pytorch/pytorch), [лицензия PyTorch](https://github.com/pytorch/pytorch/blob/v2.10.0/LICENSE), [репозиторий TorchAudio](https://github.com/pytorch/audio), [лицензия TorchAudio](https://github.com/pytorch/audio/blob/v2.10.0/LICENSE).
- **ONNX Runtime** от Microsoft обеспечивает локальную работу моделей разделения голосов. Лицензия MIT. [Microsoft](https://github.com/microsoft), [репозиторий ONNX Runtime](https://github.com/microsoft/onnxruntime), [лицензия](https://github.com/microsoft/onnxruntime/blob/main/LICENSE).
- **FFmpeg и FFprobe** от команды FFmpeg проверяют загруженные файлы, извлекают звук и готовят копию записи для просмотра в браузере. В контейнере используется стандартная сборка Debian, её исполняемые файлы распространяются под GPL версии 2 или более поздней. [Проект FFmpeg](https://ffmpeg.org/about.html), [репозиторий FFmpeg](https://github.com/FFmpeg/FFmpeg), [условия распространения пакета Debian](https://metadata.ftp-master.debian.org/changelogs/main/f/ffmpeg/ffmpeg_5.1.9-0%2Bdeb12u1_copyright).
- **SoundFile и libsndfile** читают подготовленную звуковую дорожку для разделения голосов. SoundFile разработал Бастиан Бехтольд, лицензия BSD-3-Clause. libsndfile создал Эрик де Кастро Лопо, лицензия LGPL версии 2.1 или более поздней. [Бастиан Бехтольд](https://github.com/bastibe), [репозиторий SoundFile](https://github.com/bastibe/python-soundfile), [лицензия SoundFile](https://github.com/bastibe/python-soundfile/blob/master/LICENSE), [Эрик де Кастро Лопо](https://github.com/erikd), [репозиторий libsndfile](https://github.com/libsndfile/libsndfile), [условия libsndfile](https://github.com/libsndfile/libsndfile/blob/master/src/sndfile.c).
- **Python 3.12** от Python Software Foundation и сообщества разработчиков выполняет серверную часть приложения. [Python Software Foundation](https://www.python.org/psf/), [репозиторий CPython](https://github.com/python/cpython/tree/3.12), [лицензия PSF версии 2](https://docs.python.org/3.12/license.html).
- **SQLite** от Ричарда Хиппа и команды SQLite хранит учётные записи, сведения о записях и переписку на сервере приложения. Авторы передали исходный код и документацию в общественное достояние. [Команда SQLite](https://sqlite.org/crew.html), [репозиторий SQLite](https://sqlite.org/src), [условия использования](https://sqlite.org/copyright.html).
- **Docker Engine и Docker Compose** от Docker и сообщества разработчиков собирают и запускают приложение в контейнерах. Открытый код обоих компонентов распространяется под Apache 2.0. [Команда Docker](https://github.com/docker), [репозиторий Docker Engine (Moby)](https://github.com/moby/moby), [репозиторий Docker Compose](https://github.com/docker/compose), [лицензия Moby](https://github.com/moby/moby/blob/master/LICENSE), [лицензия Compose](https://github.com/docker/compose/blob/main/LICENSE).
- **Ollama и Qwen2.5 7B** используются, когда включены вопросы по стенограмме. Ollama запускает модель на сервере. Qwen2.5 7B от команды Qwen (Alibaba Cloud) готовит ответы и может составить паспорт проекта по итогам встречи. Ollama распространяется под MIT, модель Qwen2.5 7B Instruct — под Apache 2.0. [Команда Ollama](https://github.com/ollama), [репозиторий Ollama](https://github.com/ollama/ollama), [лицензия Ollama](https://github.com/ollama/ollama/blob/v0.13.5/LICENSE), [команда Qwen](https://huggingface.co/Qwen), [репозиторий модели и лицензия](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct).
- **nginx** изначально разработал Игорь Сысоев. При отдельной установке nginx принимает запросы по HTTP или HTTPS и передаёт их приложению. Лицензия BSD-2-Clause. [Проект nginx и авторство](https://nginx.org/en/), [репозиторий nginx](https://github.com/nginx/nginx), [лицензия](https://nginx.org/LICENSE).

## Лицензия

Код приложения распространяется по [лицензии MIT](LICENSE). Она разрешает использовать, изменять и распространять код при сохранении уведомления об авторских правах и текста лицензии. У сторонних компонентов и весов моделей свои условия, они описаны выше.
