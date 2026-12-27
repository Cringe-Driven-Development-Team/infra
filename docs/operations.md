# Эксплуатация Cellestial

## Запуск стенда

Инфраструктуру в Selectel создаёт [Pulumi](../pulumi/README.md): проект, сервисного пользователя с ключами S3, сети, виртуальные серверы и DNS-записи. У шлюза есть публичный IP. Для фронтенда и статики используются публичные [бакеты S3](../pulumi/README.md#бакеты) за CDN. Бэкенд обращается к публичному бакету аватарок и приватному бакету блокнотов без CDN

[Ansible](../ansible/README.md) создаёт пользователя для деплоя, настраивает SSH, файрвол, Docker Compose и Caddy с сертификатами Let's Encrypt. Caddy работает на шлюзе, Go API и Postgres на приватной VPS2

При первом запуске следуй [пошаговой инструкции](../RUNBOOK.md). В ней указаны значения для ручного ввода, команды и рабочие каталоги

1. Создай ресурсы командой `pulumi up`
2. На сервере с новым диском запусти `ansible-playbook bootstrap.yml`
3. Настрой сервер командой `ansible-playbook site.yml`
4. Запусти `ansible-playbook verify.yml` и сверь результат с [описанием проверок](../ansible/README.md#проверки-verifyyml)

## Ansible Vault

Чтобы править секреты и запускать плейбуки локально, получи пароль Vault лично у Дениса или менторов. Сохрани пароль вне репозитория в `~/.config/cdd-vault-pass` с правами `600`. Укажи путь к файлу в `ANSIBLE_VAULT_PASSWORD_FILE`

Редактируй секреты через `ansible-vault edit`. При сохранении Ansible снова шифрует файл. Коммить только зашифрованный `vault.yml`. Команды и порядок работы смотри в разделе [«Секреты (ansible-vault)»](../ansible/README.md#секреты-ansible-vault)

## Релизы VPS3

Версии обоих приложений VPS3 хранятся в `/opt/hooks/releases.json` (`desired` и `confirmed`), а не в inventory. При обычном обновлении инфраструктуры выбранные digest обоих сервисов сохраняются

После успешной публикации каждого образа workflow передаёт один неизменяемый digest в [Auxiliary deploy](../.github/workflows/auxiliary-deploy.yml). Все операции записи в production используют общую группу `infra-production`

[Первая установка и восстановление состояния релизов](../RUNBOOK.md#vps3-releases)
