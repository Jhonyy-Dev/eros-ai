# Pagos con Stripe (venta de mensajes)

La tienda vive dentro del chat: el botón **Comprar tokens** abre 4 planes, el alumno elige,
paga en la página de Stripe y vuelve a Eros, que confirma el pago y le suma los mensajes.

## Precios y números

Se vende **mensajes**, no tokens crudos. Un mensaje es una respuesta completa y su costo máximo ya
está acotado por `MAX_TOKENS`; si se vendieran tokens, una sola respuesta larga (hasta 20.000) se
comería el saldo de golpe y el alumno no podría calcular cuánto le queda.

| Plan | Precio | Mensajes | Mensajes por dólar | Costo modelo* | Comisión Stripe** | Neto | Margen |
|---|---|---|---|---|---|---|---|
| Aprendiz | US$ 10 | 100 | 10 | 0,60 | 0,59 | 8,81 | 88,1% |
| Junior | US$ 25 | 250 | 10 | 1,50 | 1,03 | 22,47 | 89,9% |
| Developer | US$ 50 | 500 | 10 | 3,00 | 1,75 | 45,25 | 90,5% |
| Senior Developer | US$ 100 | 1.000 | 10 | 6,00 | 3,20 | 90,80 | 90,8% |

\* Costo del modelo estimado en **US$ 0,006 por mensaje** (`COSTO_MENSAJE_USD`): incluye la persona
(~4.000 tokens de entrada), la respuesta, los reintentos y las continuaciones. El costo real medido
del modelo DeepSeek V4.1 Flash ronda la mitad; el panel del profe muestra el costo medido y
recalcula el neto con ese número cuando ya hay datos (con US$ 0,003 el margen sube ~10 puntos).

\*\* Comisión de Stripe: 2,9% + US$ 0,30 por cobro (tarjeta, Estados Unidos). Si cobrás en otro país
o con otra tarifa, cambiá el cálculo en `server/pagos.py` (`resumen()`).

El precio por mensaje **baja** al subir de plan, así el paquete grande es el que conviene.

Para cambiar precios o cantidades: `PRECIOS` al principio de `server/pagos.py`. Es la única fuente:
el navegador pide los planes a `/api/precios`, no los tiene escritos.

## Cómo se instala en Render (una sola vez)

1. Entrar al panel de Render → servicio `eros-ai` → **Environment**.
2. Agregar la variable **`STRIPE_SECRET_KEY`** con la clave secreta (`sk_live_...`).
   Marcarla como secreta. Sin esta variable la tienda muestra "los pagos no están habilitados".
3. (Opcional, recomendado) Agregar **`STRIPE_WEBHOOK_SECRET`**:
   - Stripe → Developers → Webhooks → Add endpoint.
   - URL: `https://eros-ai.onrender.com/api/stripe/webhook`
   - Eventos: `checkout.session.completed` y `checkout.session.async_payment_succeeded`.
   - Copiar el `whsec_...` que muestra y pegarlo en Render.
   Sin webhook funciona igual: la página de confirmación le pregunta a Stripe cada pocos segundos.
   El webhook sirve para acreditar aunque el alumno cierre el navegador antes de volver.
4. Guardar. Render reinicia solo (1-2 min).

La clave **nunca** va al repositorio, ni al navegador, ni a los logs. El repo es público:
si alguna vez se pega una clave ahí, hay que rotarla en Stripe.

## Cómo funciona el cobro

1. El alumno toca **Comprar tokens** → `GET /api/precios` (planes desde el servidor).
2. Elige un plan → `POST /api/pago/checkout` → el servidor crea la sesión de Stripe con
   `Idempotency-Key` (dos clics seguidos no generan dos cobros) y devuelve la URL de la pasarela.
3. El navegador va a `checkout.stripe.com`. **La tarjeta la escribe el alumno en Stripe**; Eros no
   la ve, no la recibe y no la guarda.
4. Stripe vuelve a `/pago?sesion=cs_...`. Esa página consulta `GET /api/pago/estado`, el servidor le
   pregunta a Stripe por esa sesión (nunca confía en el navegador) y, si `payment_status == paid`,
   acredita los mensajes.
5. También se acredita por webhook firmado (`POST /api/stripe/webhook`, HMAC-SHA256, tolerancia 300 s).

## Cuota: cómo se gastan los mensajes comprados

- Cada clave de invitación sigue dando **10 mensajes** (`MENSAJES_POR_CLAVE`).
- Cuando la clave se agota, los mensajes salen del **saldo comprado** (`datos/saldos.json`).
- Los mensajes comprados **no vencen** y no se reinician a medianoche.
- Si el modelo falla antes de escribir, el mensaje (de la clave o comprado) se devuelve.

## Idempotencia y disco efímero

- Cada sesión de pago se acredita **una sola vez**: la marca queda en `datos/compras.json` por `cs_...`.
- Render free borra el disco al reiniciar. Al arrancar, un hilo de fondo (cada 10 minutos) **reconcilia**
  contra Stripe: lista las sesiones pagadas y vuelve a acreditar las que falten. Un pago no se pierde
  aunque el archivo desaparezca.
- Lo que sí se pierde en un reinicio son los **contadores de gasto** (no el saldo pagado, porque se
  reconstruye desde Stripe).

## Para probar sin cobrar

1. Crear claves de **modo test** en Stripe (`sk_test_...`, `pk_test_...`) y ponerlas en el `.env` local.
2. Tarjeta de prueba: `4242 4242 4242 4242`, cualquier fecha futura, cualquier CVC.
3. `python pruebas\pagos.py` → 34 comprobaciones sin red (precios, firma, acreditación, cuota).
4. `python pruebas\pagos.py` con `STRIPE_API` apuntando a un Stripe de mentira prueba el flujo completo
   sin mover dinero (ver `probar_pago_e2e.py` en la carpeta temporal).

## Dónde se ve la plata

Panel del profe → **ventas de mensajes (Stripe)**: recaudado, ventas pagadas, mensajes vendidos,
neto y margen, pagos que quedaron sin completar, comisión de Stripe y la tabla de las últimas ventas.

## Reembolsos

Se hacen desde el panel de Stripe (Payments → el pago → Refund). Stripe devuelve el dinero y Eros
**no** descuenta los mensajes ya acreditados: si querés quitarle el saldo, borrá la entrada del alumno
en `datos/saldos.json` (o pedime el botón y lo agrego).
