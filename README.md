# Polymarket Sports Late-Value Scanner

Scanner que detecta ineficiencias de precio en mercados deportivos de Polymarket. Cruza resultados en tiempo real de ESPN con los precios del Gamma API de Polymarket para encontrar mercados donde el resultado ya es claro pero el precio aun no se actualizo.

![Python](https://img.shields.io/badge/Python-3.9+-blue)
![Polymarket](https://img.shields.io/badge/Platform-Polymarket-purple)
![ESPN](https://img.shields.io/badge/Data-ESPN%20API-red)

## Como funciona

```
Resultado deportivo en ESPN (score en vivo)
              ↓
    Gamma API de Polymarket (precio actual)
              ↓
    Si el resultado es claro pero el precio
    no lo refleja → edge detectado
              ↓
    Entrada automatica en modo live
```

## Stack tecnico

- **Python 3.9+** con asyncio
- **ESPN API** — scores y resultados en tiempo real
- **Polymarket Gamma API** — precios de mercados deportivos
- **aiohttp** — requests asincronos

## Instalacion

```bash
git clone https://github.com/Arcan17/polymarket-sports-scanner.git
cd polymarket-sports-scanner

python -m venv venv
source venv/bin/activate

pip install -r requirements.txt

cp .env.example .env
# Editar .env con tus configuraciones
```

## Uso

```bash
# Modo paper (sin dinero real)
TRADING_MODE=paper python main.py
```

## Configuracion

| Variable | Descripcion | Default |
|---|---|---|
| `TRADING_MODE` | paper o live | paper |
| `MIN_EDGE` | Edge minimo para entrar | 0.02 |
| `MAX_HOURS_TO_CLOSE` | Horas maximas al cierre del mercado | 2 |
| `BET_SIZE_USDC` | Tamano de apuesta en USDC | 1.0 |
| `SCAN_INTERVAL_S` | Intervalo de escaneo en segundos | 30 |

## Autor

Bastian — Python Developer
Vina del Mar, Chile
