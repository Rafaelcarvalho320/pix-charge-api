# pix-charge-api

[![ci](https://github.com/Rafaelcarvalho320/pix-charge-api/actions/workflows/ci.yml/badge.svg)](https://github.com/Rafaelcarvalho320/pix-charge-api/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

API assíncrona para criar cobranças Pix, com vários lojistas no mesmo serviço. FastAPI, PostgreSQL, SQLAlchemy async, métricas Prometheus e logs em JSON.

*[English summary below](#english-summary).*

> **Não movimenta dinheiro e não fala com nenhum banco.** O código "copia e cola" gerado é real, mas quem marca uma cobrança como paga é uma rota de simulação, desligada por padrão.

## O problema

Criar uma cobrança é fácil. Difícil é o que acontece em volta:

- o cliente perde a conexão e tenta de novo: **uma** cobrança ou duas?
- pagamento e cancelamento chegam no mesmo instante: qual vale?
- o lojista A descobre o id de uma cobrança do lojista B: o que ele vê?

Este projeto é sobre essas três perguntas, e cada uma tem um teste que a provoca com requisições simultâneas.

## Como funciona

```
POST /v1/charges                           cria (exige Idempotency-Key)
GET  /v1/charges                           lista, mais novas primeiro
GET  /v1/charges/{id}
POST /v1/charges/{id}/cancel
POST /v1/charges/{id}/simulate-payment     só com PIX_CHARGE_SANDBOX=true
GET  /health/live · /health/ready · /metrics
```

| Pergunta | Resposta no código |
| --- | --- |
| Tentativa repetida | `UNIQUE (tenant_id, idempotency_key)`. Consultar antes de inserir não basta: duas requisições simultâneas não encontram nada e as duas inserem |
| Mesma chave, corpo diferente | `422`, em vez de devolver a cobrança antiga como se fosse a nova |
| Pagar e cancelar juntos | a condição está no `UPDATE ... WHERE status = 'pending'`; o banco deixa passar exatamente um e o outro recebe `409` |
| Cobrança de outro lojista | `404`, a mesma resposta de um id que nunca existiu |
| Valor | centavos inteiros, do JSON ao banco. Nenhum `float` |
| Expiração | calculada na leitura; não existe tarefa em segundo plano que possa atrasar |

## Rodando localmente

```bash
git clone https://github.com/Rafaelcarvalho320/pix-charge-api && cd pix-charge-api
docker compose up --build --detach --wait api

docker compose exec api pix-charge-admin create-tenant \
  --name "Loja Exemplo" --city Belem --pix-key loja@example.com
# mostra a chave de API uma única vez

curl http://127.0.0.1:8000/v1/charges \
  -H "Authorization: Bearer $CHAVE" -H "Idempotency-Key: pedido-0001" \
  --json '{"cents": 1990, "reference": "pedido-0001"}'
```

A documentação interativa fica em <http://127.0.0.1:8000/docs>.

Sem Docker, os testes rodam em SQLite:

```bash
pip install ".[dev]"
pytest
```

No CI, a mesma suíte roda em SQLite **e** em PostgreSQL 16, e depois o `docker compose` sobe e uma cobrança é criada pelo contêiner em execução.

## Segurança e dados

- A chave de API tem 256 bits aleatórios e só o hash é guardado. Não há como exibi-la de novo.
- Não existe rota HTTP que crie lojistas. Isso é feito pelo `pix-charge-admin`, por quem tem acesso ao servidor.
- Os logs guardam o modelo da rota (`/v1/charges/{charge_id}`), o status e o tempo. Não guardam corpo, chave nem id, e um teste procura por eles.
- `X-Request-ID` recebido de fora só é aceito se tiver um formato simples. Caso contrário, é trocado, para ninguém escrever no log.
- O contêiner roda sem root, e a senha do `compose.yaml` é pública de propósito: serve só para desenvolvimento.

## Decisões que moldaram o código

- **Paginação por posição, não por `OFFSET`.** Com `OFFSET`, uma cobrança criada durante a leitura empurra as outras e repete uma delas na página seguinte. O teste cria cobranças no meio da paginação.
- **Métricas usam o modelo da rota.** Com o caminho real, cada cobrança criaria uma série nova no Prometheus.
- **Middleware ASGI puro**, sem `BaseHTTPMiddleware`, que executa a rota em outra tarefa.
- **O CRC do código Pix é conferido contra um exemplo publicado**, byte a byte, e contra o valor de referência do algoritmo.

## Limitações

- Gera QR Code **estático**. A cobrança dinâmica (`/cob`) exige convênio com um banco.
- `/metrics` não tem autenticação: deixe-o acessível só na rede interna.
- Não há limite de requisições por lojista.
- O isolamento entre lojistas é feito nas consultas, não com *row-level security* do PostgreSQL.
- Chave Pix do tipo CNPJ é aceita apenas no formato numérico.

## English summary

An async, multi-tenant API for Pix (Brazilian instant payment) charges built with FastAPI, async SQLAlchemy and PostgreSQL. It never moves money: payments are simulated by a route that is off by default. The focus is on what surrounds a charge: retries made idempotent by a database constraint, pay/cancel races settled inside a conditional `UPDATE`, tenant isolation that answers 404, keyset pagination, Prometheus metrics with bounded labels, and JSON logs without personal data. CI runs the suite on SQLite and PostgreSQL, then creates a charge through the running container.

## Licença

[MIT](LICENSE)
