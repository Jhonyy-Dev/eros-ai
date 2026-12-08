# Pagos con Stripe (venta de mensajes y de API)

La tienda vive dentro del chat. El botón **Comprar tokens** abre la pestaña **Chat** y el botón
**Quiero la API** abre la pestaña **API**. El alumno elige un plan, paga en la página de Stripe,
vuelve a `/pago` y Eros confirma el pago y acredita el saldo (o muestra el rechazo).

## Precios

Cada plan trae una base y un **regalo** que crece con el plan. El precio por unidad baja al subir
de paquete y el margen se mantiene arriba del 85% en chat y del 70% en API.

### Chat (mensajes)

| Plan | Precio | Base | Regalo | Total | US$ por mensaje | Costo modelo* | Stripe** | Neto | Margen |
|---|---|---|---|---|---|---|---|---|---|
| Aprendiz | US$ 10 | 100 | +10 | 110 | 0,091 | 0,66 | 0,59 | 8,75 | 88% |
| Junior | US$ 25 | 250 | +40 | 290 | 0,086 | 1,74 | 1,03 | 22,23 | 89% |
| Developer | US$ 50 | 500 | +100 | 600 | 0,083 | 3,60 | 1,75 | 44,65 | 89% |
| Senior Developer | US$ 100 | 1.000 | +250 | 1.250 | 0,080 | 7,50 | 3,20 | 89,30 | 89% |

### API (peticiones)

Mismo precio y mismas cantidades, pero cada petición cuesta más al modelo (contexto de IDE, más
entrada y más salida): se calcula con US$ 0,02 por petición.

| Plan | Precio | Base | Regalo | Total | Costo modelo* | Stripe** | Neto | Margen |
|---|---|---|---|---|---|---|---|---|
| Aprendiz | US$ 10 | 100 | +10 | 110 | 2,20 | 0,59 | 7,21 | 72% |
| Junior | US$ 25 | 250 | +40 | 290 | 5,80 | 1,03 | 18,17 | 73% |
| Developer | US$ 50 | 500 | +100 | 600 | 12,00 | 1,75 | 36,25 | 73% |
| Senior Developer | US$ 100 | 1.000 | +250 | 1.250 | 25,00 | 3,20 | 71,80 | 72% |

\* Costo del modelo estimado (`COSTO_MENSAJE_USD`, por defecto US$ 0,006). El panel del profe muestra
el costo **medido real** y recalcula el neto con ese número cuando ya hay datos.

\*\* Comisión de Stripe: 2,9% + US$ 0,30 por cobro.

Para cambiar precios, cantidades o regalos: `CHAT` y `API_PLANES` al principio de `server/pagos.py`.
Es la única fuente; el navegador pide el catálogo a `/api/precios`.

## Cómo se instala en Render (una sola vez)

1. Panel de Render → servicio `eros-ai` → **Environment**.
2. **Edit** → agregar `STRIPE_SECRET_KEY` con la clave secreta (`sk_live_...`) → **Save Changes**.
   Sin esa variable la tienda muestra "los pagos todavía no están habilitados".
3. El webhook ya está creado: endpoint `we_1UkWyv4qmPNKzlX2JkJwXBqM` en Stripe, apuntando a
   `https://eros-ai.onrender.com/api/stripe/webhook`, con los eventos `checkout.session.completed` y
   `checkout.session.async_payment_succeeded`. Funciona **sin** cargar el secreto: cada aviso se
   verifica preguntándole a Stripe si esa sesión está paga (nunca se confía en el cuerpo del aviso).
   Si algún día cargás `STRIPE_WEBHOOK_SECRET` (Stripe → Webhooks → el endpoint → signing secret),
   además se exige la firma HMAC y un aviso sin firma se rechaza con 400.
4. Verificación: `/panel` muestra si la clave llegó (`sk_live… · 107 caracteres · pagos HABILITADOS`).

La clave **nunca** va al repositorio, ni al navegador, ni a los logs.

## Cómo funciona el cobro

1. El alumno elige un plan → `POST /api/pago/checkout` con `{plan}`.
2. El servidor crea la sesión de Stripe con `Idempotency-Key` (dos clics = un cobro) y devuelve la URL.
3. El navegador va a `checkout.stripe.com`: la tarjeta se escribe en Stripe, Eros no la ve.
4. Stripe vuelve a `/pago?sesion=cs_...`. Esa página consulta `GET /api/pago/estado`; el servidor le
   pregunta a Stripe (nunca confía en el navegador) y acredita si `payment_status == paid`.
5. Si el pago no se completa o la sesión vence, la misma página muestra **"El pago no se completó"**
   con el detalle, sin acreditar nada.
6. También se acredita por webhook firmado (`POST /api/stripe/webhook`, HMAC-SHA256, tolerancia 300 s).

## La API para VS Code, Hermes o Cline

Cada compra de API genera una **clave propia**, derivada del `SESSION_SECRET` y de la sesión de pago:
no se guarda en ningún archivo legible y se recupera aunque Render borre el disco.

```
POST https://eros-ai.onrender.com/v1/chat/completions
Authorization: Bearer eros_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
Content-Type: application/json

{"model":"eros-ai","messages":[{"role":"user","content":"hola"}]}
```

Respuesta en formato OpenAI (`choices[0].message.content`, `usage`). También existe
`POST /api/v1/chat` con respuesta simple (`{"respuesta": "..."}`) y `GET /api/v1/estado` con el saldo.

Cada llamada descuenta una petición. Al agotarse responde 429 con el aviso de comprar otra clave.
Las claves se ven y se copian desde el panel del profe (sección "claves de API vendidas").

## Cuota del chat

- Cada clave de invitación da **10 mensajes** (`MENSAJES_POR_CLAVE`).
- Cuando se agota, los mensajes salen del saldo comprado (`datos/saldos.json`).
- Los mensajes comprados no vencen y no se reinician a medianoche.
- Si el modelo falla antes de escribir, el mensaje vuelve.

## Idempotencia y disco efímero

- Cada sesión de pago se acredita **una sola vez**, marcada por `cs_...` en `datos/compras.json`.
- Un hilo de fondo reconcilia contra Stripe cada 10 minutos: si Render borra el disco, los saldos
  pagados se reconstruyen solos.
- Las claves de API son derivadas, así que siguen funcionando después de un reinicio.

## Probar sin cobrar

1. Claves de modo test (`sk_test_...`) en el `.env` local.
2. Tarjeta `4242 4242 4242 4242`, cualquier fecha futura, cualquier CVC.
3. `python pruebas\pagos.py` → 51 comprobaciones sin red (precios, márgenes > 50%, firma del webhook,
   acreditación, cuota, claves de API).

## Reembolsos

Se hacen desde Stripe (Payments → el pago → Refund). Eros no descuenta el saldo acreditado: si querés
quitarlo, borrá la entrada del alumno en `datos/saldos.json`.
