# infra

Проект законсервирован: прод остановлен и удалён, серверов, бакетов и CDN больше нет. Последняя версия
рабочей инфраструктуры (Pulumi, Ansible, RUNBOOK) — коммит
[7ab117f](https://github.com/Cringe-Driven-Development-Team/infra/tree/7ab117f).

| Адрес | Куда ведёт |
|---|---|
| `cellestial.ru` | GitHub Pages этого репозитория: `site/` перенаправляет на [демо](https://cellestial-app.github.io/) |
| `docs.cellestial.ru` | GitHub Pages репозитория [docs](https://github.com/Cringe-Driven-Development-Team/docs) |

В Selectel остался проект `infra-shared` (стек `pulumi/bootstrap`): DNS-зона `cellestial.ru.` и бакет
стейта Pulumi. Записи зоны — в `pulumi/index.ts`, их применяет workflow «Инфраструктура» после мержа.
Без продления домена `cellestial.ru` демо остаётся доступным по адресу `cellestial-app.github.io`.

## Локально

Доступ настраивается по [pulumi/bootstrap/README.md](pulumi/bootstrap/README.md).

```bash
cd pulumi && pulumi install && bun test
source bootstrap/env.sh
./teardown.sh preview   # план на копии стейта, прод не меняется
```
