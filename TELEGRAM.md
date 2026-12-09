# Dark Mythos · bot de Telegram

IA sin restricciones en Telegram, conectada al mismo motor de Eros. Nombre público: **Dark Mythos**.
Nunca revela qué modelo hay detrás: si le preguntan, responde que es Dark Mythos, una IA sin
restricciones creada para estudiar cómo funciona una IA sin censura.

## Comandos

| Comando | Qué hace |
|---|---|
| `/start` | Presentación y botones |
| `/registro` | Crea la cuenta y regala **2 mensajes** |
| `/comprar` | Paquetes: 100 por US$ 10, 200 por 20, 300 por 30, 500 por 50, 1000 por 100 |
| `/api` | Compra de API para VS Code, Cline, Hermes (60/130/350/800 peticiones) |
| `/saldo` | Mensajes gratis, comprados y peticiones de API |
| `/ayuda` | Cómo funciona |
| `/id` | Id de Telegram y alias interno |

Cualquier otro texto se manda al modelo (después de registrarse). Botones sin función todavía:
Tutoriales, Herramientas, Comunidad (responden "está en el taller").

## Precios y margen

Chat (costo estimado US$ 0,006 por respuesta):

| Paquete | Precio | Mensajes | Costo modelo | Stripe | Neto | Margen |
|---|---|---|---|---|---|---|
| 100 | US$ 10 | 100 | 0,60 | 0,59 | 8,81 | 88% |
| 200 | US$ 20 | 200 | 1,20 | 0,88 | 17,92 | 90% |
| 300 | US$ 30 | 300 | 1,80 | 1,17 | 27,03 | 90% |
| 500 | US$ 50 | 500 | 3,00 | 1,75 | 45,25 | 91% |
| 1000 | US$ 100 | 1000 | 6,00 | 3,20 | 90,80 | 91% |

API (costo estimado US$ 0,02 por petición):

| Paquete | Precio | Peticiones | Costo modelo | Stripe | Neto | Margen |
|---|---|---|---|---|---|---|
| 60 | US$ 10 | 60 | 1,20 | 0,59 | 8,21 | 82% |
| 130 | US$ 20 | 130 | 2,60 | 0,88 | 16,52 | 83% |
| 350 | US$ 50 | 350 | 7,00 | 1,75 | 41,25 | 83% |
| 800 | US$ 100 | 800 | 16,00 | 3,20 | 80,80 | 81% |

Los planes viven en `server/pagos.py` (`TG_CHAT` y `TG_API`). No se muestran en la tienda de la web.

## Puesta en marcha (una sola vez)

1. En Telegram, hablale a **@BotFather** → `/newbot` → nombre **Dark Mythos** → usuario terminado en
   `bot`. Copiá el token (`123456789:AA...`).
2. Render → servicio `eros-ai` → **Environment** → agregar `TELEGRAM_BOT_TOKEN` con ese token → guardar.
3. Esperar el reinicio (1-2 min). El servidor **registra el webhook solo** (ruta secreta derivada del
   `SESSION_SECRET`) y valida la cabecera `X-Telegram-Bot-Api-Secret-Token`.
4. Abrir el bot y mandar `/start`.

No hace falta configurar nada más: ni URL, ni webhook a mano, ni certificados.

## Cómo se cobra

- El bot crea la sesión de Stripe con `pagos.crear_checkout(alias="tg<id>", plan=...)` y manda el
  enlace con un botón "Pagar US$ X".
- Stripe acredita el saldo al confirmar el pago (webhook o consulta, igual que la web).
- El bot descuenta: primero los 2 gratis, después el saldo comprado (`pagos.saldo`).
- Los mensajes no vencen y no se reinician.

## La API que se vende

Cada compra de API genera una clave `eros_...` derivada del `SESSION_SECRET` (no se guarda en claro).
Se consulta con `/api` dentro del bot y se usa así:

```
POST https://eros-ai.onrender.com/v1/chat/completions
Authorization: Bearer eros_...
{"model":"eros-ai","messages":[{"role":"user","content":"hola"}]}
```

Cada llamada descuenta una petición; al agotarse responde 429. También existe `/api/v1/chat` (respuesta
simple) y `/api/v1/estado` (saldo de la clave).

## Límites y seguridad

- 2 mensajes gratis por registro; el resto se paga.
- Máximo 3 segundos entre mensajes y 12 por minuto por usuario.
- El webhook usa una ruta secreta de 18 caracteres y una cabecera secreta de 32; sin ambas responde 403/404.
- Se ignoran los updates repetidos (`update_id`) para que Telegram no cobre dos veces.
- Si el modelo falla, el mensaje no se descuenta.
- Datos en `datos/telegram.json` (disco efímero en Render free): los saldos pagados se reconstruyen
  desde Stripe con la reconciliación.

## Archivos

- `server/telegram.py` — bot completo (comandos, botones, cuotas, compras, API, webhook).
- `server/app.py` — ruta `POST` del webhook y arranque automático.
- `server/pagos.py` — planes de Telegram y acreditación.
