# Servicio de Fingerprinting - Skip Intro / Créditos

Detecta automáticamente dónde empieza/termina la intro y dónde empiezan
los créditos de un episodio, comparando el audio contra otros episodios
de la misma serie+temporada (mismo enfoque que usa IntroSkipper de Jellyfin).

## 1. Dependencias del sistema

```bash
sudo apt-get update
sudo apt-get install ffmpeg libchromaprint-tools
```

Verificá que quedaron instalados:
```bash
ffmpeg -version
fpcalc -version
```

## 2. Instalación del servicio

```bash
cd fingerprint-service
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## 3. Levantar el servicio

```bash
python app.py
```

Por defecto corre en `http://0.0.0.0:5000`.

## 4. Cómo usarlo

### Analizar un episodio (llamar una vez por episodio, cuando se agrega/reproduce por primera vez)

```bash
curl -X POST http://localhost:5000/analyze \
  -H "Content-Type: application/json" \
  -d '{
    "episode_url": "http://tu-xtream-panel/series/USER/PASS/12345.mp4",
    "series_id": "serie_123",
    "season": 1,
    "episode_id": "ep_01"
  }'
```

- Con el **primer** episodio de una temporada: se guarda el fingerprint
  pero responde `"status": "pending"` (todavía no hay con qué comparar).
- Desde el **segundo** episodio en adelante: compara contra el primero
  guardado y devuelve los timestamps calculados, guardándolos también
  para el episodio de referencia si no los tenía.

### Consultar los timestamps ya calculados (esto es lo que llama tu Player)

```bash
curl http://localhost:5000/segments/serie_123/1/ep_01
```

Respuesta:
```json
{
  "status": "ok",
  "introStart": 12.4,
  "introEnd": 87.9,
  "creditsStart": 1310.2,
  "creditsEnd": null
}
```

## 5. Desplegar gratis en Render (sin VPS)

No necesitás servidor propio. [Render](https://render.com) tiene un plan free
real (sin tarjeta de crédito) que soporta Docker, y ya te dejé el
`Dockerfile` + `render.yaml` listos para esto.

**Paso a paso:**

1. Subí esta carpeta (`fingerprint-service/`) a un repositorio de GitHub.
   Tiene que incluir: `app.py`, `requirements.txt`, `Dockerfile`, `render.yaml`.
2. Entrá a [render.com](https://render.com) y creá una cuenta (con GitHub es más rápido).
3. Click en **New +** → **Web Service**.
4. Conectá tu repositorio de GitHub (Render te va a pedir autorización).
5. Render detecta el `Dockerfile` automáticamente (Runtime: **Docker**).
   Elegí el plan **Free**.
6. Click en **Create Web Service**. El primer build tarda unos minutos
   (instala ffmpeg + chromaprint dentro del contenedor).
7. Cuando termine, Render te da una URL pública tipo:
   `https://streamflix-intro-skip.onrender.com`
8. Esa es la URL que va en `BASE_URL` de tu `NetworkModule.kt` en Android
   — con la barra `/` final: `https://streamflix-intro-skip.onrender.com/`

**Cosas a tener en cuenta con el plan free de Render:**
- El servicio se "duerme" después de 15 minutos sin recibir pedidos. El
  próximo pedido lo despierta, pero tarda ~30-60s en responder esa
  primera vez. Para este caso de uso (análisis en background, no en
  tiempo real) no es un problema grave.
- Da 750 horas gratis por mes, más que de sobra para un proyecto personal.
- La base de datos SQLite (`fingerprints.db`) vive en el disco del
  contenedor: si Render redeploya el servicio (por ejemplo, al hacer push
  de un cambio), **se pierde lo que tenías guardado**. Para un proyecto
  personal en etapa de pruebas está bien. Si más adelante te molesta,
  la solución es mover esa data a una base externa (Render tiene Postgres
  gratis por 30 días, o usar un disco persistente de pago).

## 6. Notas importantes / próximos pasos razonables

- **Rendimiento**: el análisis de un episodio (descarga parcial + ffmpeg +
  fpcalc) tarda entre unos segundos y ~1 minuto según tu conexión al
  panel Xtream. No lo llames de forma síncrona bloqueando al usuario:
  ideal es dispararlo en background la primera vez que alguien reproduce
  un episodio nuevo, y que la próxima vez ya esté cacheado en `skip_segments`.
- **Concurrencia**: `app.run()` de Flask con el servidor de desarrollo
  no es para producción. Para un proyecto personal alcanza, pero si
  vas a tener varios usuarios simultáneos, correlo detrás de `gunicorn`.
- **Precisión**: el algoritmo de correlación (`find_matching_segment`)
  es un baseline funcional, no tan afinado como el de Netflix/IntroSkipper.
  Los parámetros `MATCH_DISTANCE_THRESHOLD`, `MIN_MATCH_FRAMES` y
  `MAX_OFFSET_FRAMES` en `app.py` son los que más vas a querer ajustar
  si ves falsos positivos/negativos.
- **Créditos finales variables**: si algunas temporadas tienen créditos
  de duración distinta entre episodios, la detección por "cola" funciona
  peor. Podés forzar un fallback simple (ej: últimos 90s del episodio)
  cuando `creditsStart` viene `null`.
