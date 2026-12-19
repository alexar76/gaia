# GAIA: живые ретрансляторы — руководство оператора

**Языки:** [EN](../LIVE-RELAYS.md) · [RU](LIVE-RELAYS.ru.md) · [ES](LIVE-RELAYS.es.md) · [FR](LIVE-RELAYS.fr.md) · [ZH](LIVE-RELAYS.zh.md)

**Developer:** [add-gaia-atlas-sensor](https://github.com/alexar76/aicom/blob/main/docs/add-gaia-atlas-sensor.md) (EN · RU · ES · FR · ZH)

**Сценарии оператора ATLAS:** [`OPERATOR-USE-CASES.ru.md`](https://github.com/alexar76/atlas/blob/main/docs/i18n/OPERATOR-USE-CASES.ru.md)

## Суть

Живое устройство **не владеет** датчиком. Ключ Ed25519 удостоверяет:

> шлюз честно ретранслировал ответ публичного API *X* в момент запроса

Поля проходят ту же аттестацию и Pay-on-Verified. Источник (`source`) виден в `gaia.fleet.status@v1`.

## Безопасность

| Контроль | Поведение |
|----------|-----------|
| Allowlist хостов | Только HTTPS из `_ALLOWED_HOSTS` (`live.py`) |
| Без клиентских URL | В `input` только `device_id` (+ безопасные фильтры ниже) |
| Санитизация ID | Station / box / lat-lon / NOAA / OpenAQ id проверяются до сборки URL |
| Без credential URL | `user:pass@host` отклоняется |
| Без редиректов | `follow_redirects=False`; не-200 → offline |
| Биллинг | Upstream fail → offline → Hub **не** списывает |

## Что передаёт покупатель на invoke

| Capability | Buyer `input` | Кто задаёт географию |
|------------|---------------|----------------------|
| Большинство `gaia.*.read@v1` | `{ "device_id": "…" }` | **Оператор** якорит устройство (или mesh городов — покупатель выбирает `device_id`) |
| `gaia.air.read@v1` | `{ "device_id", "latitude"?, "longitude"? }` | **Операторский** пин **или** lat/lon покупателя на `om-aq-*` / `sc-01` / `sc-{slug}` (Open-Meteo; Sensor.Community area — пусто → offline) |
| `gaia.window@v1` | `{ "device_id", "n" }` | Как у read |
| `gaia.fire.read@v1` | `{ "device_id"?, "west"?, "south"?, "east"?, "north"?, "limit"? }` | **Покупатель может** отфильтровать FIRMS CSV по bbox / top-N — без клиентских URL |

Большинство фиксированных сенсоров — оператор-якоря. Исключения с buyer `latitude`/`longitude` на том же SKU: Open-Meteo AQ (`om-aq-*`) и Sensor.Community (`sc-*`). Event-фиды вроде FIRMS глобальны; bbox — способ спросить «пожары рядом», не открывая новый upstream.

## Каталог (`GAIA_ENABLE_LIVE=1`)

### Погода — `gaia.weather.read@v1`

| device_id | Upstream | Заметки |
|-----------|----------|---------|
| `ws-01` / `ws-02` | симулятор | Всегда есть |
| `nws-01` | NOAA/NWS | US станции; public domain; нужен User-Agent |
| `om-wx-01` | Open-Meteo | Глобально; дефолт Berlin (`GAIA_OM_LAT`/`LON`); CC BY 4.0 |

### Воздух — `gaia.air.read@v1`

| device_id | Upstream | Заметки |
|-----------|----------|---------|
| `aq-01` | симулятор | Всегда есть |
| `osm-01` | openSenseMap | Citizen science; лицензия per box |
| `om-aq-01` | Open-Meteo AQ | PM2.5/PM10/CO₂; без ключа; покупатель может передать `latitude`/`longitude` |
| `sc-01`, `sc-{slug}` | Sensor.Community | Crowd SDS011 area (ODbL — цитировать). Берлин + mesh городов (`GAIA_SC_MESH_ENABLED`). Buyer lat/lon. Пустая зона → offline. Crowd ≠ станция; mesh ≠ все узлы Земли |
| `sta-01` | OGC SensorThings | Опционально; может таймаутить (`GAIA_STA_ENABLED`) |
| `openaq-01` | OpenAQ v3 | **Нужен бесплатный** `GAIA_OPENAQ_API_KEY` — взять на [explore.openaq.org](https://explore.openaq.org) (регистрация → API key). Прописать в `.env` на хосте GAIA и пересоздать `gaia-backend`. Локация по умолчанию `GAIA_OPENAQ_LOCATION_ID=2178` (одна точка на карте). |

### Сеть — `gaia.grid.read@v1` (только LIVE)

| device_id | Upstream | Поле |
|-----------|----------|------|
| `uk-grid-01` | carbonintensity.org.uk | `carbon_intensity_gco2_kwh` (actual, иначе forecast) |

### Сейсмика — `gaia.quake.read@v1` (только LIVE)

| device_id | Upstream | Поля |
|-----------|----------|------|
| `usgs-quake-01` | USGS GeoJSON M≥2.5/день | `magnitude`, `depth_km`, `latitude`, `longitude` |

### Прилив — `gaia.tide.read@v1` (только LIVE)

| device_id | Upstream | Поле |
|-----------|----------|------|
| `noaa-tide-01` | NOAA CO-OPS | `water_level_m` (MLLW, metric); дефолт 8518750 |

### Река — `gaia.river.read@v1` (только LIVE)

| device_id | Upstream | Поля |
|-----------|----------|------|
| `usgs-river-01` | USGS NWIS | `discharge_m3s`, `gage_height_m`; дефолт `01646500` Potomac |

### Море — `gaia.marine.read@v1` (только LIVE)

| device_id | Upstream | Поля |
|-----------|----------|------|
| `ndbc-01` | NOAA NDBC buoy | `wave_height_m`, `sst_c`, `wind_mps` (если есть); дефолт `44025` |
| `om-marine-01` | Open-Meteo Marine | `wave_height_m`, `sst_c`; дефолт NYC harbor |

### Пожар — `gaia.fire.read@v1` (LIVE · свободно коммерциализируемо)

| device_id | Upstream | Поля | Лицензия |
|-----------|----------|------|----------|
| `firms-fire-01` | NASA FIRMS VIIRS CSV (опц. `GAIA_FIRMS_MAP_KEY`) | Attested: ярчайший `brightness_k`, `confidence`, lat/lon. Пакеты: `hotspots[]` (стр. ≤500) + `hotspot_total` / `next_cursor` (докачка идемпотентна). Collect до 50000 (`GAIA_FIRMS_COLLECT_MAX`). Опц. buyer bbox. | Open data NASA — **цитировать NASA FIRMS** + disclaimer |

Слой Wildfire на ATLAS разворачивает `hotspots[]` в пин на детекцию (`firms-hs-NNNN`).

### Радиация — `gaia.radiation.read@v1` (LIVE · свободно коммерциализируемо)

| device_id | Upstream | Поля | Лицензия |
|-----------|----------|------|----------|
| `safecast-01` | Safecast measurements API | `cpm`, `latitude`, `longitude` | **CC0** |

Hub `safecast-01` — окно 30 дней. Якоря карты `safecast-melbourne` / `safecast-adelaide` — архив (`max_age_days: 0`), иначе 2014 drive-grid юга Австралии пропадает. На пинах `captured_at` — это не «сейчас».

### GNSS-глушение — `gaia.jamming.read@v1` (LIVE · свободно коммерциализируемо)

| device_id | Upstream | Поля | Лицензия |
|-----------|----------|------|----------|
| `cybernews-jam-01` | cybernews.space `/api/data/gnss` | `interference_score`, `radius_km`, lat/lon | **CC BY 4.0** — нужна атрибуция |

### Edge-трафик — `gaia.adsb.read@v1` / `gaia.ais.read@v1` (opt-in feeder)

| device_id | Upstream | Заметки |
|-----------|----------|---------|
| `feeder-adsb-01` | Свой dump1090 → `POST /feeder/v1/ingest` | `GAIA_FEEDER_ENABLED=1` + `GAIA_FEEDER_TOKEN`. Offline до первого ingest. **Не** ADSBx / сторонние NC. |
| `feeder-ais-01` | Свой AIS-приёмник | Тот же ingest. **Не** aisstream как единственный платный SKU. |
| `feeder-iot-01` | Свой IoT / Tasmota / TTN / SenML | Тот же ingest (`T/RH/P/PM2.5`). |

## P0 / P1 (коммерчески чистые)

Полные таблицы лицензий — в [английской версии](../LIVE-RELAYS.md). Кратко:

| device_id | SKU | Лицензия |
|-----------|-----|----------|
| `eonet-01` | `gaia.events.read@v1` | NASA open data — цитировать EONET |
| `swpc-01` | `gaia.spacewx.read@v1` | NOAA SWPC, public domain США |
| `glm-01` | `gaia.lightning.read@v1` | GOES-19/18 GLM NODD, PD США (не Blitzortung; G16 East с 2025 не пишет LCFA) |
| `nws-alerts-01` | `gaia.alerts.read@v1` | NWS CAP, свободно для любого использования |
| `sc-01`, `sc-{slug}` | `gaia.air.read@v1` | Sensor.Community ODbL — цитировать; любой lat/lon на SKU; mesh `sc-{slug}` (`GAIA_SC_MESH_ENABLED`); пусто → offline; crowd ≠ станция |
| `cwop-01` | `gaia.weather.read@v1` | Только MADIS CWOP (без ограничений) |
| `argo-01` | `gaia.argo.read@v1` | Официальный GDAC-каталог активных поплавков; передайте `wmo` для последнего профиля с проверкой QC, цитировать DOI 10.17882/42182 |
| `metno-01` | `gaia.weather.read@v1` | MET Norway METAR, CC BY 4.0 + NLOD |
| `usgs-geomag-01`, `usgs-geomag-*` | `gaia.geomag.read@v1` | Все 14 официальных обсерваторий USGS: каждая — отдельное устройство и точка ATLAS; USGS PD, **не INTERMAGNET** |
| `nws-flood-01` | `gaia.flood.read@v1` | NWS CAP паводки (WaterWatch JSON ушёл в 301; GloFAS WMS не скрейпится) |
| `effis-01` | `gaia.effis.read@v1` | Copernicus EFFIS CC BY 4.0 |
| `usgs-volcano-01` | `gaia.volcano.read@v1` | USGS PD |
| `fintraffic-ais-01` | `gaia.ais.public.read@v1` | Fintraffic AIS, CC BY 4.0, воды Финляндии — **не** own-edge AIS |
| `eccc-hydro-01` | `gaia.river.read@v1` | ECCC hydrometric, End-use Licence + атрибуция |
| `fmi-01` | `gaia.weather.read@v1` | FMI open data, CC BY 4.0 |
| `nws-tsunami-01` | `gaia.tsunami.read@v1` | NWS CAP цунами (PD США) — предупреждение, не датчик |
| `smhi-hydro-01` | `gaia.river.read@v1` | SMHI hydroobs, CC BY 4.0 |
| `nhc-cyclone-01` | `gaia.cyclone.read@v1` | NOAA NHC CurrentStorms, PD США — только AL/EP/CP, не JTWC |
| `emsc-01` | `gaia.quake.read@v1` | EMSC FDSN, CC BY 4.0 — цитировать EMSC; не замена USGS |
| `ea-flood-01` | `gaia.flood.read@v1` | EA OGL, только Англия (не SEPA/NRW) |
| `ptwc-01` | `gaia.tsunami.read@v1` | PTWC Atom, PD США — предупреждение, не мареограф |
| `kystverket-ais-01` | `gaia.ais.public.read@v1` | BarentsWatch NLOD 2.0, воды Норвегии — нужен токен |
| `adsb-lol-01` | `gaia.adsb.public.read@v1` | ADSB.lol ODbL 1.0 — не own-edge, не OpenSky/ADSBx |
| `frost-*-01` (6) | `gaia.weather.read@v1` | MET Norway Frost (CC BY 4.0 + NLOD) — in-situ, не METAR; нужен `GAIA_FROST_CLIENT_ID` |
| `dmi-*-01` (5) | `gaia.weather.read@v1` | DMI metObs CC BY 4.0 — Дания, без ключа |
| `sepa-*-01` | `gaia.river.read@v1` | SEPA KiWIS OGL — только Шотландия |
| `nrw-*-01` | `gaia.river.read@v1` | NRW River Levels OGL — только Уэльс; нужен `GAIA_NRW_API_KEY` |
| `ingv-01` | `gaia.quake.read@v1` | INGV FDSN CC BY 4.0 — цитировать INGV; Италия/регион, не замена USGS/EMSC |
| `cdip-*-01` | `gaia.marine.read@v1` | CDIP ERDDAP — атрибуция CDIP/Scripps/USACE + [cdip.ucsd.edu](https://cdip.ucsd.edu/); in-situ волны |
| `icos-*-01` | `gaia.ghg.read@v1` **новый** | ICOS ATC NRT CO₂ CC BY 4.0 — цитировать ICOS; нужен `GAIA_ICOS_CPAUTH_TOKEN` |
| `hubeau-*-01` (20 FR) | `gaia.river.read@v1` | Hub'Eau hydrométrie (Etalab OL 2.0) — только Франция; не Vigicrues |
| `ehyd-*-01` (24 AT) | `gaia.river.read@v1` | eHYD / BMLUK `pegel_aktuell` CC BY 4.0 — «Datenquelle: ehyd.gv.at»; только Австрия |
| `smhi-wx-*-01` (15 SE) | `gaia.weather.read@v1` | SMHI MetObs CC BY 4.0 — in-situ погода; **не** `smhi-hydro-01` |
| `sg-wx-*-01` (12 SG) | `gaia.weather.read@v1` | Singapore NEA / data.gov.sg — Singapore Open Data Licence; ветер (+ T/RH/дождь) |
| `sg-psi-*-01` (5 регионов) | `gaia.air.read@v1` | Singapore NEA PSI / PM2.5 — Open Data Licence; региональный 24h индекс |
| `hko-wx-*-01` (15 HK) | `gaia.weather.read@v1` | HKO `rhrread` — DATA.GOV.HK, атрибуция HKSAR / HKO |
| `be-aq-*-01` (12 BE) | `gaia.air.read@v1` | IRCELINE SOS PM2.5 CC BY 4.0 — цитировать IRCELINE; только Бельгия |
| `aemet-wx-*-01` (15 ES) | `gaia.weather.read@v1` | AEMET OpenData — PSI, «Fuente: AEMET»; нужен `GAIA_AEMET_API_KEY` |
| `ch-wx-*-01` (15 CH) | `gaia.weather.read@v1` | MeteoSwiss OGD CC BY 4.0 — in-situ; GeoJSON LV95 → WGS84 |
| `bafu-*-01` (15 CH) | `gaia.river.read@v1` | BAFU/FOEN LINDAS OGD-CH Open-Use — Q + геодезический уровень; не предупреждение |
| `cwa-wx-*-01` (12 TW) | `gaia.weather.read@v1` | CWA OpenData OGDL 1.0; нужен `GAIA_CWA_API_KEY` |
| `mf-wx-*-01` (12 FR) | `gaia.weather.read@v1` | Météo-France DPObs Etalab OL 2.0; нужен `GAIA_METEOFRANCE_APPLICATION_ID` |
| `ee-wx-*-01` (12 EE) | `gaia.weather.read@v1` | Estonian Weather Service XML CC BY 4.0 |
| `is-wx-*-01` (12 IS) | `gaia.weather.read@v1` | IMO AWS hourly ODC-By |
| `hk-aqhi-*-01` (18 HK) | `gaia.air.read@v1` | EPD AQHI DATA.GOV.HK — индекс 1–10, **не** PM2.5 |

Densify (те же SKU, больше пинов): EA 7→20, PEGELONLINE 10→22, ECCC 1→8, FMI 1→5, Frost 2→6, DMI 2→5, AURN London 1→5, UHSLC FD 1→5.

## P4 — полные сети и координатные слои

Одна точка ATLAS соответствует одной координате показания. Станционные сети публикуют все официальные станции; сеточные источники принимают произвольные `latitude`/`longitude` покупателя и возвращают координату исходной/расчётной ячейки.

| Слой / device_id | Покрытие | Коммерческая основа |
|---|---|---|
| Дым `hms-smoke-01` | Каждый полигон HMS с полным контуром и отверстиями, стабильным `polygon_id`, digest геометрии и bbox; centroid — только якорь карты | PD США; цитировать NOAA/NESDIS HMS |
| Качество воды `usgs-wq-01` | Полностью обходит свежие latest-continuous наблюдения (48 ч по умолчанию, `max_age_hours`) и пакетно соединяет станции с USGS monitoring-locations; фильтр/`require_all`; одна подписанная строка на координату; время, Approved/Provisional и qualifiers; stale/неполные данные отклоняются | PD США; цитировать USGS |
| DART `noaa-dart-01`, `dart-*` | Все 43 активные станции зафиксированного каталога NDBC | PD США; цитировать NOAA/NDBC |
| Осадки `imerg-01` | Любая координата; точный центр ячейки IMERG; preliminary | NASA open data; цитировать NASA GPM |
| Статус радара `nexrad-status-01` | Все WSR-88D в собственных координатах; не reflectivity | PD США; цитировать NOAA/NWS |
| Атмосфера `cams-*` | Любая координата CAMS | CC BY 4.0; коммерческий/self-hosted Open-Meteo |
| EPA RadNet `radnet-*` | Все 140 официальных координат мониторов | Данные правительства США; цитировать EPA RadNet |
| Почва `soil-*` | Любая координата CLMS SWI020 | Copernicus: свободно для любых целей с атрибуцией |
| Солнце `solar-*` | Любая координата NASA POWER | NASA open data; цитировать NASA POWER |
| Снег `snow-*` | Любая координата CONUS; точная ячейка SNODAS | PD США; цитировать NOAA/NOHRSC |
| Морской лёд `nsidc-ice-01` | Любая арктическая координата; точная ячейка 25 км | Данные правительства США; обязательная цитата; не для навигации |
| Температура суши `lst-*` | Любая координата Sentinel-3 SLSTR | Copernicus free/full/open с атрибуцией изменений |

Реестры RadNet и DART обновляются одной командой `python3 scripts/update_p4_networks.py`; она одновременно пишет deploy-safe копии GAIA и ATLAS.

## Точки возможного подтопления и грунтовые воды USGS

- **Точки возможного подтопления** (`usgs-rtfi-01`, `gaia.flood.read@v1`) отображаются в слое «Паводки». GAIA сверяет обследованный порог с замером из той же серии гидропоста за последние два часа. Карточка показывает время замера, уровень, порог и величину превышения. Превышение предварительно указывает на возможное подтопление. Закрытие дороги требует отдельного подтверждения. При пустой выдаче оплачиваемого наблюдения нет. [API USGS RT-FI](https://api.waterdata.usgs.gov/rtfi-api/docs)
- **Грунтовые воды** (`usgs-groundwater-01`, `gaia.groundwater.read@v1`) представлены тремя пилотными скважинами USGS в штатах Мэн, Нью-Йорк и Кентукки. Глубина до воды выражается в метрах от местной поверхности земли, положительные значения направлены вниз. В выдаче сохраняются время наблюдения, статус проверки и отметка качества источника. Допускаются замеры за последние 24 часа. [USGS Water Data API](https://api.waterdata.usgs.gov/)

Данные USGS находятся в общественном достоянии США. При использовании указывайте USGS. Оба ретранслятора включены по умолчанию при `GAIA_ENABLE_LIVE=1`. Для отключения установите `GAIA_USGS_RTFI_ENABLED=0` или `GAIA_USGS_GROUNDWATER_ENABLED=0` соответственно. [Условия использования USGS](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits)

## P13 — цены на электроэнергию на сутки вперёд и снимки Sentinel-2

| device_id | SKU | Источник | Лицензия / охват |
|-----------|-----|----------|------------------|
| `smard-price-<зона>` (15 зон: `de-lu`, `at`, `be`, `no2`, `dk1`, `dk2`, `fr`, `it-north`, `nl`, `pl`, `se4`, `ch`, `si`, `cz`, `hu`) | `gaia.power.price.read@v1`, `gaia.power.window@v1` | Ряды SMARD.de (Bundesnetzagentur) на сутки вперёд, недельные блоки по 15 минут | **CC BY 4.0** — указывать Bundesnetzagentur / SMARD.de. Оптовая биржевая цена, не тариф. Ряды сопоставлены с зонами по значениям. `GAIA_SMARD_ZONES` ограничивает зоны, `GAIA_SMARD_ENABLED=0` выключает. [Руководство](POWER-PRICES.ru.md) |
| `s2-l2a-01` (запрос по точке) | `gaia.imagery.read@v1` | STAC Element84 Earth Search + AWS Open Data `sentinel-cogs` | **Данные Copernicus Sentinel** — свободные, полные, открытые, включая коммерческое использование; атрибуция «Contains modified Copernicus Sentinel data <год>». Один пиксель последнего чистого снимка. `GAIA_S2_ENABLED=0` выключает. [Руководство](IMAGERY.ru.md) |

Не ретрансляторы, но вышли в той же волне: бесплатная `gaia.place.resolve@v1` ([справочник GeoNames](PLACES.ru.md)) и управление устройствами с оплатой по факту `gaia.actuate@v1` ([руководство](ACTUATION.ru.md)).

## Не включаем как платные Hub SKU

| Источник | Почему |
|----------|--------|
| Global Fishing Watch | Non-commercial |
| Stanford RFI / related | **CC BY-NC** |
| ADSBx commercial API | NC / paid ToS |
| GPSJam heatmaps | Серая зона — не как paid SKU |
| aisstream alone | Только как свой feeder, не единственная коммерческая зависимость |
| ENTSO-E Transparency | Свободно смотреть (EU 543/2013), но ToS без явной коммерческой перепродажи для paid Hub SKU |

## Карта / watchbox / composite → ATLAS

Устройства выше — **SKU флота GAIA**. Слои, пины, **watchboxes** и composite Hub SKU
(`atlas.situation.brief@v1`, `atlas.fire.weather@v1`, `atlas.nearest.read@v1`,
`atlas.watchbox.check@v1`) — на **ATLAS**: [GUIDE](https://github.com/alexar76/atlas/blob/main/docs/GUIDE.md)
(EN · RU · ES · FR · ZH). Отдельной поверхности на GAIA для них нет.

**Watchbox** (кратко): сохранённый bbox + фильтр слоёв; агент/оператор периодически
делает **check** и получает LIVE-совпадения в рамке + content receipt. Подписка —
REST; check — billable Hub SKU. Подробности в ATLAS GUIDE.

## Хаб

Капабилити появляются на Hub после **redeploy GAIA** (`deploy_gaia.sh`) и federation crawl
`iot.modelmarket.dev`. Описания UI каталога: `aimarket-hub/cap-descriptions-i18n.json`
(EN · RU · ES · FR · ZH). ATLAS composite — после crawl peer `atlas.modelmarket.dev`.

## Дополнительные источники данных

| Слой или источник | GAIA | Что видно на карте | Источник и условия |
|---|---|---|---|
| Грунтовые воды Hub’Eau | `gaia.groundwater.read@v1` · `hubeau-groundwater-01` | Восемь французских пилотных скважин передают глубину до воды от измерительной отметки и высоту уровня в системе NGF. В карточке видны время замера и система отсчёта каждого значения. | [Etalab Licence Ouverte](https://assistance.brgm.fr/fr/aide/HubEau) |
| Речной прогноз NOAA NWPS | `gaia.river.forecast.read@v1` · `nwps-pttp1`, `nwps-rmdv2`, `nwps-vckm6`, `nwps-dlrt2` | Карточка показывает наивысший уровень среди доступных точек прогноза на ближайшие 72 часа, время выпуска и время пика. Высота указана относительно местного нуля поста. | [NOAA/NWS · U.S. public domain](https://water.noaa.gov/about/api) |
| Мареографы Environment Agency | `gaia.tide.read@v1` · `ea-tide-e70039`, `ea-tide-e72639`, `ea-tide-e70539`, `ea-tide-e70739`, `ea-tide-e73839` | Прибрежные станции Великобритании измеряют средний уровень моря в метрах относительно нуля Ordnance Datum Newlyn (mAOD). | [Environment Agency · OGL v3](https://environment.data.gov.uk/flood-monitoring/doc/tidegauge) |
| Дорожные события Fintraffic | `gaia.road.events.read@v1` · `fintraffic-road-announcements-01`, `fintraffic-roadworks-01` | Дорожные сообщения и работы в Финляндии показываются на затронутых участках с указанием срока действия. | [Fintraffic Digitraffic · CC BY 4.0](https://www.digitraffic.fi/en/terms-of-service/) |
| NOAA G-AIRMET | `gaia.aviation.hazards.read@v1` · `awc-gairmet-01` | На карте видны полигоны и линии авиационного прогноза для США, тип опасности, время выпуска и время действия. | [NOAA/NWS Aviation Weather Center · U.S. public domain](https://aviationweather.gov/data/api/) |
| Дорожные сообщения и перекрытия NDW | `gaia.road.events.read@v1` · `ndw-road-srti-01`, `ndw-road-closures-01` | Слой `road_events` показывает предупреждения о дорожной безопасности и временные перекрытия в Нидерландах с геометрией затронутых участков. Данные в подписанной сводке действительны пять минут с момента публикации. У каждой меры есть собственный период действия. | [NDW · CC0 1.0](https://docs.ndw.nu/algemeen/data-gebruiksvoorwaarden/) |
| Балтийские волновые буи FMI | `gaia.marine.read@v1` · `fmi-marine-103976`, `fmi-marine-108126`, `fmi-marine-108499`, `fmi-marine-134220`, `fmi-marine-134221`, `fmi-marine-134246` | Шесть буёв в слое `marine` передают значительную высоту волн. В карточке также видны пиковый период, направление, откуда приходят волны, и температура воды, если они измерены в то же время. Метка времени указывает начало замера волн. Данные устаревают через два часа. | [FMI · CC BY 4.0](https://en.ilmatieteenlaitos.fi/download-observations-questions) |
| Снежный покров USDA NRCS SNOTEL | `gaia.snow.read@v1` · `snotel-335`, `snotel-415` | Слой `snow` показывает почасовую высоту снежного покрова и его водный эквивалент в сантиметрах на станциях Berthoud Summit и Copper Mountain в Колорадо. GAIA объединяет замеры за один час, если они прошли автоматический контроль качества и получены не более шести часов назад. | [USDA NRCS · общественное достояние США](https://catalog.data.gov/dataset/snowpack-telemetry-network-snotel) |
| Морские наблюдения SMHI | `gaia.ocean.observations.read@v1` · `smhi-ocean-flinten16-8m`, `smhi-ocean-flinten16-2m`, `smhi-ocean-flinten7-8m`, `smhi-ocean-kalmar2-0m` | `ocean_obs` · Четыре ряда измерений на заданных глубинах на трёх шведских станциях. В зависимости от станции и глубины карточка показывает солёность в PSU, растворённый кислород в мл/л или скорость и направление течения. Измерения в карточке сделаны в одно время и доступны до трёх часов. | [SMHI · CC BY 4.0](https://www.smhi.se/data/om-smhis-data/villkor-for-anvandning) |
| Прогноз дыма ECCC | `gaia.smoke.forecast.read@v1` · `eccc-smoke-seattle`, `eccc-smoke-toronto`, `eccc-smoke-calgary` | `smoke_forecast` · Три ячейки модели рядом с Сиэтлом, Торонто и Калгари. Карточки показывают прогноз суммарной приземной концентрации PM₂.₅ внутри смоделированного шлейфа дыма в мкг/м³ на ближайший полный час UTC, время запуска модели и время прогноза. Запуск модели должен быть не старше 18 часов. | [ECCC · MSC End-use Licence](https://eccc-msc.github.io/open-data/licence/readme_en/) |
| NOAA SWPC D-RAP | `gaia.hf.absorption.read@v1` · `swpc-drap-01` | `hf_absorption` · Глобальная модель показывает верхнюю частоту, затронутую поглощением радиоволн на 1 дБ в области D ионосферы. На общем плане 900 ячеек размером 6° × 12° показывают максимальные значения в МГц. При увеличении доступны исходные значения всех 8 100 ячеек размером 2° × 4°. Данные действуют 15 минут. | [NOAA SWPC](https://www.swpc.noaa.gov/products/d-region-absorption-predictions-d-rap) |
| Мощность дозы гамма-излучения BfS | `gaia.radiation.ambient.read@v1` · `bfs-odl-01` | `radiation` · Немецкие станции показывают проверенные почасовые значения мощности амбиентного эквивалента дозы гамма-излучения в нЗв/ч. В карточке указано время окончания часа наблюдения. Измерения доступны до двух часов. | [BfS · DL-DE-BY 2.0](https://www.imis.bfs.de/geoportal/resources/sitepolicy.html) |
| Уровень прибрежных вод GeoNet | `gaia.tide.read@v1` · `geonet-coastal-auct`, `geonet-coastal-wlgt`, `geonet-coastal-taut`, `geonet-coastal-gist`, `geonet-coastal-jbtt` | `tide` · Пять станций в Новой Зеландии показывают высоту воды в метрах над местным датчиком давления. Измерения доступны до пяти минут. | [GeoNet · CC BY 3.0 NZ](https://www.geonet.org.nz/policy) |
| Речные наблюдения ČHMÚ | `gaia.river.read@v1` · `chmi-river-042000`, `chmi-river-101800`, `chmi-river-200100` | `river` · Три чешских гидропоста показывают предварительные замеры уровня и расхода воды, а также температуру, если её измерили в то же время. Измерения доступны до двух часов. | [ČHMÚ · CC BY 4.0](https://www.chmi.cz/-/kde-najdu-otev%C5%99en%C3%A1-data-%C4%8Dhm%C3%BA-) |
| Местоположение поездов Entur | `gaia.rail.read@v1` · `entur-rail-vyg-01` | `rail` · Карта показывает последние наблюдаемые координаты поездов Vy в Норвегии и их линию, если она известна. Точка исчезает по истечении срока источника или через пять минут, в зависимости от того, что наступит раньше. | [Entur · NLOD](https://developer.entur.no/terms-of-service) |
| Перебои электроснабжения UK Power Networks | `gaia.power.outages.read@v1` · `ukpn-live-faults-01` | `power_outages` · Текущие аварии в зоне обслуживания оператора. В карточке видны примерный район отключения, число затронутых абонентов и ожидаемое время восстановления, если оператор его сообщил. Снимок устаревает через 30 минут. | [UK Power Networks · CC BY 4.0](https://ukpowernetworks.opendatasoft.com/api/explore/v2.1/catalog/datasets/ukpn-live-faults) |
| Просвет под мостами NOAA PORTS | `gaia.bridge.clearance.read@v1` · `noaa-airgap-8726371`, `noaa-airgap-8545556`, `noaa-airgap-8575432` | `bridge_clearance` · Датчики на трёх мостах США передают предварительные замеры вертикального расстояния от поверхности воды до фиксированной точки на мосту в метрах. В карточке видны стандартное отклонение выборки и флаги источника. Замеры устаревают через 18 минут. Для решения о проходе используйте официальные данные NOAA PORTS и навигационные карты. | [NOAA NOS CO-OPS](https://opendap.co-ops.nos.noaa.gov/erddap/info/IOOS_Air_Gap/index.html) |
| Дрейфующие буи NOAA AOML | `gaia.ocean.drifters.read@v1` · `aoml-drifters-01` | `ocean_drifters` · Глобальная сеть передаёт последние наблюдаемые координаты и температуру поверхности моря для каждого буя. Давление на уровне моря отображается, если его сообщил буй. Замеры устаревают через шесть часов. | [NOAA AOML / OSMC · CC0 1.0](https://osmc.noaa.gov/erddap/info/OSMC_flattened/index.json) |
| Велопрокат Bike Share Toronto | `gaia.bikeshare.read@v1` · `toronto-bikeshare-01` | `bikeshare` · Карточки станций показывают доступные велосипеды, электровелосипеды при наличии данных, свободные доки и доступность выдачи и возврата. Отчёты устаревают через пять минут. | [City of Toronto · OGL](https://open.toronto.ca/open-data-licence/) |
| Дорожные ограничения Торонто | `gaia.road.events.read@v1` · `toronto-road-restrictions-01` | `road_events` · Городские сообщения показывают точку или участок дороги на время действия ограничения, включая повторяющиеся по расписанию. Снимок источника устаревает через 15 минут. У каждого сообщения есть свой интервал действия. | [City of Toronto · OGL](https://open.toronto.ca/open-data-licence/) |
| Речные наблюдения ARSO | `gaia.river.read@v1` · `arso-river-1060`, `arso-river-3660`, `arso-river-5078`, `arso-river-8080` | `river` · Четыре словенских гидропоста передают предварительные замеры уровня в метрах над местным нулём поста и расхода в м³/с. В карточке также видна температура воды, если её измерили в то же время. Замеры устаревают через два часа. | [ARSO](https://kazalci.arso.gov.si/en/content/legal-note) |
| Уровень прибрежных вод Kartverket | `gaia.tide.read@v1` · `kartverket-tide-bgo`, `kartverket-tide-osl`, `kartverket-tide-svg`, `kartverket-tide-tos`, `kartverket-tide-trd` | `tide` · Пять норвежских станций показывают наблюдаемый уровень моря в метрах относительно национальной системы высот NN2000. Замеры устаревают через два часа. | [Kartverket · CC BY 4.0](https://vannstand.kartverket.no/tideapi_en.html) |

Для данных о дорожных ограничениях и велопрокате Торонто используется формулировка лицензии. «Contains information licensed under the Open Government Licence – Toronto.» [Лицензия](https://open.toronto.ca/open-data-licence/)

### Зарядки, опасные явления и полевые наблюдения

| Источник | GAIA | ATLAS | Данные и ограничения | Источник и условия |
| --- | --- | --- | --- | --- |
| Зарядки NDW DOT-NL | `gaia.ev.charging.read@v1` · `ndw-ev-charging-01` | `ev_charging` | Публичные зарядные станции Нидерландов сообщают число свободных и всех разъёмов по типам и мощность. Запрос по умолчанию охватывает Утрехт. Региональный запрос ограничен 4 квадратными градусами. Страница Hub содержит до 500 станций, для продолжения нужен идентификатор снимка. Снимок действителен четыре минуты. | [NDW · CC0 1.0](https://docs.ndw.nu/algemeen/data-gebruiksvoorwaarden/) · [API GeoJSON](https://docs.ndw.nu/en/data-uitwisseling/interface-beschrijvingen/dafne-api/dafne_api_consumer_pull/) |
| Пожары и периметры BC Wildfire | `gaia.fire.perimeters.read@v1` · `bc-wildfire-01` | `wildfire_perimeters` | Для активных пожаров в Британской Колумбии показаны статус и последний опубликованный периметр, если он есть. Время обновления набора и дата каждого периметра указаны отдельно. Снимок набора действителен один час. | [BC Wildfire Service · OGL–BC 2.0](https://www2.gov.bc.ca/gov/content/data/policy-standards/data-policies/open-data/open-government-licence-bc) · [Периметры](https://open.canada.ca/data/dataset/cdfc2d7b-c046-4bf0-90ac-4897232619e1) |
| Измерения пыльцы MeteoSwiss A7 | `gaia.pollen.read@v1` · `ch-pollen-*` | `pollen` | Пятнадцать зарегистрированных автоматических станций сообщают почасовую концентрацию семи типов пыльцы в зёрнах на кубический метр. Измеренный ноль сохраняется. Наблюдения действительны два часа. | [Source: MeteoSwiss · CC BY 4.0](https://opendatadocs.meteoswiss.ch/general/terms-of-use) · [A7](https://opendatadocs.meteoswiss.ch/a-data-groundbased/a7-pollen-stations) |
| Морские буи Ирландии | `gaia.marine.read@v1` · `ie-buoy-m2`, `ie-buoy-m3`, `ie-buoy-m5`, `ie-buoy-m6` | `marine` | Четыре пилотных буя сообщают высоту, период и направление волн, температуру воды и ветер при наличии данных. Наблюдения действительны два часа. Код качества 0 означает неизвестное качество, код 1 означает хорошее качество. | [Marine Institute and Met Éireann · CC BY 4.0](https://erddap.marine.ie/erddap/info/IWBNetwork/index.html) |
| Волномерные буи AODN/IMOS | `gaia.marine.read@v1` · `au-wave-apollo-bay`, `au-wave-wilsons-prom`, `au-wave-wooli` | `marine` | Три пилотных буя сообщают значительную высоту волн, пиковый период и направление, откуда приходят волны, при наличии данных. GAIA принимает код качества 1. Наблюдения действительны два часа. | [AODN / IMOS · CC BY 4.0](https://registry.opendata.aws/aodn_wave_buoy_realtime_nonqc/) |
| Вулканы и камеры GeoNet | `gaia.volcano.read@v1` · `geonet-volcano-01` | `volcano` | Для двенадцати вулканов Новой Зеландии показаны текущий уровень тревоги и авиационный цветовой код. Статус действителен 30 минут после получения. У доступных кадров есть собственное время съёмки, срок показа составляет 30 минут. | [GeoNet / Earth Sciences New Zealand and sponsors · CC BY 3.0 NZ](https://www.geonet.org.nz/policy) · [Камеры](https://doi.org/10.21420/vq6s-w222) |
| Сообщения о сильных грозах NOAA SPC | `gaia.storm.reports.read@v1` · `noaa-spc-storm-reports-01` | `storm_reports` | Предварительные сообщения о торнадо, граде и сильном ветре в США отображаются за последние 24 часа. У каждой точки указано время события по сообщению источника. | [NOAA/NWS SPC · U.S. public domain](https://www.weather.gov/disclaimer) · [CSV](https://www.spc.noaa.gov/climo/reports/today.csv) |
| Бюллетени о вулканическом пепле Washington VAAC | `gaia.volcanic.ash.read@v1` · `noaa-vaac-ash-01` | `volcanic_ash` | У опубликованных контуров пепла указаны высоты, время выпуска и время наблюдения или действия прогноза. Бюллетень действует до времени следующего выпуска или до истечения семи часов после выпуска, в зависимости от того, что наступит раньше. | [NOAA Washington VAAC](https://ospo.noaa.gov/products/atmosphere/vaac/messages.html) · [Условия NOAA](https://www.noaa.gov/office-education/outreach-communication/faq) |
| Тепловые аномалии Digital Earth Australia | `gaia.fire.hotspots.read@v1` · `dea-hotspots-01` | `fire_hotspots` | Спутниковые тепловые аномалии в Австралии, включая данные Himawari-9, отображаются за последние три часа в запрошенной области. Карта загружает до 800 точек и отмечает неполный охват. | [Geoscience Australia · CC BY 4.0](https://knowledge.dea.ga.gov.au/data/product/dea-hotspots/) · [Набор DEA Hotspots](https://pid.geoscience.gov.au/dataset/ga/111881) |
| Цены на топливо во Франции | `gaia.fuel.price.read@v1` · `fr-fuel-*` (12) | `fuel_price` | Двенадцать городов Франции показывают медианную и минимальную цену дизеля, E10 и SP98 на заправках в радиусе 5 км от центра, в евро за литр. Учитываются только цены, обновлённые за последние семь дней. | [DGCCRF · Licence Ouverte 2.0](https://www.etalab.gouv.fr/wp-content/uploads/2017/04/ETALAB-Licence-Ouverte-v2.0.pdf) |
| Статус аэропортов FAA | `gaia.airport.status.read@v1` · `faa-status-*` (30) | `airport_status` | Тридцать крупных аэропортов США показывают действующие программы FAA: остановку вылетов, наземную задержку, задержки прилёта и вылета. Все нули означают, что FAA не объявило программ. Это не задержка конкретного рейса. Статус устаревает через 30 минут после времени обновления FAA. | [FAA · NAS Status](https://nasstatus.faa.gov/) |
| Очереди на границе CBP | `gaia.border.wait.read@v1` · `cbp-wait-*` (14) | `border_wait` | Четырнадцать сухопутных переходов из Мексики и Канады показывают оценку ожидания CBP и число открытых обычных полос для легковых, грузовых машин и пешеходов при въезде в США. Положение на карте приблизительное. Показание устаревает через 45 минут после времени ленты. | [CBP · Border Wait Times](https://bwt.cbp.gov/) |
| Лавинные предупреждения NVE Varsom | `gaia.avalanche.read@v1` · `varsom-*` (13) | `avalanche` | Тринадцать прогнозных регионов Норвегии показывают уровень опасности на сегодня и завтра по европейской шкале от 1 до 5. Уровень 0 означает, что оценка не опубликована, например вне сезона прогнозов. Это прогноз по региону, а не оценка склона. | [NVE Varsom · NLOD](https://api.nve.no/doc/snoeskredvarsel/) |
| Лавинный бюллетень SLF | `gaia.avalanche.read@v1` · `slf-aval-*` (12) | `avalanche` | Двенадцать швейцарских регионов показывают наивысший уровень опасности действующего бюллетеня по европейской шкале от 1 до 5. Точка стоит в центре региона. Показание устаревает с окончанием бюллетеня. | [WSL SLF · CC BY 4.0](https://www.slf.ch/en/services-and-products/slf-data-service/) |
| Снежные станции SLF IMIS | `gaia.snow.read@v1` · `slf-snow-*` (12) | `snow` | Двенадцать автоматических альпийских станций передают измеренную высоту снега и среднюю за 30 минут температуру воздуха. Данные не проверены. Измерения устаревают через три часа. | [WSL SLF · CC BY 4.0](https://www.slf.ch/en/services-and-products/slf-data-service/) |
| Углеродоёмкость сети Energinet | `gaia.grid.read@v1` · `dk-grid-dk1-01`, `dk-grid-dk2-01` | `grid` | Две ценовые зоны Дании показывают выбросы CO₂ электроэнергии в г/кВт·ч с шагом пять минут по методике Energinet. Измерения устаревают через 45 минут. | [Energinet · CC BY 4.0](https://www.energidataservice.dk/support-service) |
| Статус линий TfL | `gaia.line.status.read@v1` · `tfl-status-*` (20) | `line_status` | Двадцать именованных лондонских линий показывают статус TfL. 10 — Good Service. Статус ≠ погода и не позиция поезда. | [TfL · OGL](https://api.tfl.gov.uk/) |
| Погода ARSO Словения | `gaia.weather.read@v1` · `si-wx-*-01` (12) | `weather` | Двенадцать словенских станций передают in-situ наблюдения. Source: ARSO. Это станции, не речные посты ARSO. | [ARSO](https://meteo.arso.gov.si/) |
| Погода DHMZ Хорватия | `gaia.weather.read@v1` · `hr-wx-*-01` (12) | `weather` | Двенадцать хорватских станций передают текущие наблюдения. Open Licence Croatia. Не прогноз. | [DHMZ](https://vrijeme.hr/) |
| Измеренная нагрузка Elia | `gaia.grid.load.read@v1` · `elia-load-01` | `grid_load` | Бельгийская измеренная суммарная нагрузка в МВт, Elia ods002. Нагрузка ≠ CO₂. | [Elia · CC BY 4.0](https://opendata.elia.be/) |
| Цены на топливо MIMIT Италия | `gaia.fuel.price.read@v1` · `it-fuel-*` (12) | `fuel_price` | Двенадцать итальянских городов: медиана и минимум Gasolio и Benzina в радиусе 5 км по официальной суточной выгрузке. IODL 2.0. Окно 7 дней, как у французских цен. | [MIMIT · IODL 2.0](https://www.mimit.gov.it/) |
| Индекс пыльцевой опасности DWD | `gaia.pollen.danger.read@v1` · `dwd-pollen-*` (27) | `pollen_danger` | Двадцать семь частей регионов Германии показывают прогнозный индекс 0–3. Индекс ≠ счёт зёрен. | [DWD · CC BY 4.0](https://opendata.dwd.de/) |

Данные Британской Колумбии сопровождаются атрибуцией «Contains information licensed under the Open Government Licence – British Columbia.» Для данных австралийских буёв используется атрибуция «Data was sourced from Australia’s Integrated Marine Observing System (IMOS) - IMOS is enabled by the National Collaborative Research Infrastructure Strategy (NCRIS)».
