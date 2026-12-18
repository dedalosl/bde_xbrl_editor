# BDE XBRL Editor

BDE XBRL Editor es una aplicacion de escritorio para cargar taxonomias XBRL, crear y editar documentos instancia, renderizar tablas regulatorias y validar informes financieros orientados a taxonomias del Banco de Espana.

El proyecto nace como Trabajo de Fin de Master y tiene como objetivo construir una herramienta real, mantenible y verificable para un dominio tecnico exigente: el reporting financiero en XBRL. La aplicacion combina una interfaz PySide6 con un nucleo Python independiente de Qt, de forma que la logica de taxonomias, instancias, renderizado y validacion pueda probarse automaticamente sin depender de la interfaz grafica.

## Estado del proyecto

Version actual: `0.1.1`.

El repositorio contiene:

- Aplicacion de escritorio ejecutable con `bde-xbrl-editor` o `python -m bde_xbrl_editor`.
- Carga y cache de taxonomias XBRL desde entry points locales.
- Soporte para linkbases de etiquetas, presentacion, calculo, definicion, tablas y formulas.
- Catalogo de taxonomias BDE y deteccion de cambios mediante un scraper TypeScript/Playwright incluido en el paquete.
- Creacion, apertura, edicion y guardado de documentos instancia XBRL.
- Renderizado de tablas XBRL basado en Table Linkbase PWD, utilizado por BDE.
- Validacion estructural, dimensional, de calculo y formulas.
- Runner CLI para suites de conformidad XBRL.
- Tests unitarios e integracion con `pytest` y `pytest-qt`.

## Separador decimal de la interfaz

En **Settings > Display and Loader Settings…**, elige **Dot (1234.56)** o
**Comma (1234,56)** para mostrar e introducir decimales. La preferencia se guarda
para futuras sesiones; el valor predeterminado es el punto. También está disponible
el mismo selector desde **Settings…** en la pantalla de carga.

No introduzcas separadores de miles ni mezcles punto y coma: la entrada se rechaza
sin modificar el dato. Los enteros admiten solo dígitos y un signo opcional.
Cambiar la preferencia no modifica los hechos ni el estado de guardado del documento.
Una edición ya abierta conserva su separador anterior hasta terminar; las siguientes
usan la nueva preferencia. Los valores decimales se muestran sin agrupar, redondear
ni convertir porcentajes. Los archivos XBRL siguen usando el punto y conservando la
precisión del texto original; la preferencia no repara valores inválidos importados.

## Stack tecnologico

- Lenguaje: Python 3.13+
- Interfaz grafica: PySide6
- XML/XSD: lxml y xmlschema
- XPath 2.0 y formulas XBRL: elementpath
- Caché de sesión con límites de memoria y número de taxonomías
- Scraper de catalogo BDE: TypeScript, Playwright, ts-node y npm
- Empaquetado: pyproject.toml con setuptools y estructura `src/`
- Testing: pytest, pytest-qt y pytest-benchmark
- Linting y formateo: ruff

## Instalacion

Requisitos previos:

- Python 3.13 o superior.
- Node.js 20 LTS o superior con npm. Es necesario para instalar y ejecutar el scraper BDE incluido; TypeScript, ts-node y Playwright se instalan como dependencias npm locales.
- Entorno virtual recomendado.
- En macOS, Linux o Windows con soporte grafico para ejecutar PySide6.

### Ejecucion local recomendada

Para desarrollo y pruebas locales, usar los scripts del repositorio. Crean el entorno virtual si hace falta, instalan la aplicacion Python en editable, preparan las dependencias npm del scraper BDE y lanzan la aplicacion con `python -m bde_xbrl_editor`.

En macOS o Linux:

```bash
./run.sh
```

En Windows, desde `cmd.exe`:

```bat
run.bat
```

### Instalacion manual

Crear y activar un entorno virtual:

```bash
python -m venv .venv
source .venv/bin/activate
```

En Windows:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

Instalar el proyecto en modo editable con dependencias de desarrollo:

```bash
pip install -e ".[dev]"
```

Preparar las dependencias npm del scraper BDE incluido:

```bash
python -m bde_xbrl_editor.taxonomy_catalog.scraper --setup-only
```

## Ejecucion

Lanzar la aplicacion de escritorio:

```bash
bde-xbrl-editor
```

Tambien puede ejecutarse como modulo Python:

```bash
python -m bde_xbrl_editor
```

Actualizar el catalogo BDE con el scraper incluido:

```bash
bde-xbrl-catalog-scrape
```

El scraper genera por defecto `~/.bde_xbrl_editor/taxonomies.json`. Tambien puede indicarse una ruta concreta:

```bash
bde-xbrl-catalog-scrape --output /ruta/a/taxonomies.json
```

### Documentación por estado y punto de entrada

El editor compara los códigos de las hojas y celdas de los XLSX y de las primeras
40 páginas de texto de cada PDF con los localizadores de tablas de los ficheros
`-pre.xml`. Conserva los vínculos revisados y señala los conflictos de edición.
Para vincular un documento sin asignar exige una edición explícita, una única
ficha de la misma categoría y al menos un estado que identifique el XSD.
Los XLS antiguos y los PDF escaneados sin texto quedan fuera del análisis.

El scraper de escritorio reutiliza el índice incluido y comprueba los documentos
nuevos o modificados en el BdE. Guarda el índice actualizado junto al catálogo
en `taxonomies.reporting-content.json`. Si no puede comprobar la revisión de un
fichero, mantiene las reglas anteriores. El comando de Node por sí solo usa el
índice ya generado.

Para incorporar nuevos XSD desde una caché descomprimida, ejecutar desde la raíz
del proyecto con el entorno Python activo y las dependencias del scraper instaladas.

```bash
scraper=src/bde_xbrl_editor/taxonomy_catalog/bde_taxonomies_scraper
python -m bde_xbrl_editor.taxonomy_catalog.reporting_content "$scraper/data/taxonomies.json" --cache ./cache --output "$scraper/data/reportingContent.json"
cd "$scraper"
npx --no-install ts-node src/enrichReporting.ts data/taxonomies.json data/reportingContent.json
npm run audit:reporting
```

La auditoría cuenta las URL de entrada con documentos asignados y las que tienen
evidencia en el contenido. Un enlace al nivel de ficha por sí solo no acredita
que todos sus puntos de entrada tengan documentación.

Flujo principal de uso:

1. Abrir una taxonomia XBRL desde `File > Open Taxonomy`.
2. Explorar conceptos, tablas, etiquetas, validaciones y metadatos desde la interfaz.
3. Crear una instancia nueva con `File > New Instance` o abrir una existente con `File > Open Instance`.
4. Editar hechos desde las tablas renderizadas.
5. Guardar la instancia con `File > Save` o `File > Save As`.
6. Ejecutar validaciones con `Validation > Validate Instance`.
7. Exportar resultados de validacion desde el panel de validacion.

## Comandos de desarrollo

Ejecutar todos los tests:

```bash
pytest
```

Ejecutar tests con cobertura:

```bash
python -m pytest --cov=bde_xbrl_editor --cov-report=term-missing
```

Ejecutar lint:

```bash
ruff check .
```

Formatear el codigo:

```bash
ruff format .
```

### Verificación rápida y datos externos

La instalación con `python -m pip install -e ".[dev]"` incluye `pytest-cov`.
Las pruebas muestran los motivos de omisión (`-ra`) y rechazan marcadores desconocidos.
En entornos sin pantalla, usar `QT_QPA_PLATFORM=offscreen` (los tests también lo establecen
por defecto).

```bash
# Mismo alcance que CI: incluye regresiones unitarias del runner de conformidad.
python -m pytest -m "not external_conformance" --cov=bde_xbrl_editor --cov-report=term-missing

# Smoke tests con datos externos: manifiestos y comportamiento del runner.
python -m pytest -m external_conformance -v

# Solo lectura de suites, sin ejecutar los casos marcados como lentos.
python -m pytest -m "external_conformance and not slow" -v
```

**Una batería verde no certifica conformidad XBRL.** Algunos smoke tests comprueban
que el runner completa y devuelve un informe, incluso si contiene casos fallidos.
Los datos ausentes producen omisiones explícitas; una ejecución vacía del runner
es `INCOMPLETE`, nunca aprobada. Para evaluar conformidad, ejecutar el CLI de la
sección siguiente con los datos preparados y revisar tanto el informe como el
código de salida.

El flujo de GitHub Actions ejecuta lint y pruebas rápidas con cobertura en Python 3.13,
y publica informes de pruebas y cobertura como artefactos. No descarga suites externas
ni presenta esas pruebas como una certificación. La cobertura se informa sin imponer
un umbral arbitrario; las pruebas de fidelidad siguen siendo necesarias.

## Distribucion y empaquetado

Hay dos formas de distribuir la aplicacion.

La distribucion Python normal (`wheel` o `sdist`) se genera desde `pyproject.toml`. Incluye el scraper BDE en TypeScript y un catalogo JSON inicial, pero no incluye `node_modules` ni los navegadores de Playwright. En este modo, la maquina donde se instale debe tener Python 3.13+ y Node.js/npm.

Despues de instalar la aplicacion, el scraper se prepara con:

```bash
python -m bde_xbrl_editor.taxonomy_catalog.scraper --setup-only
```

Este comando crea una copia de trabajo en `~/.bde_xbrl_editor/bde_taxonomies_scraper` e instala alli las dependencias npm. Los scripts `run.sh` y `run.bat` ejecutan este paso automaticamente.

Tambien puede generarse un paquete standalone/offline con PyInstaller:

```bash
pip install -e ".[dev,build]"
python scripts/build_offline_package.py
```

En Windows, usar el lanzador especifico que resuelve los comandos `npm.cmd` y `npx.cmd`:

```powershell
python scripts/build_offline_package_windows.py
```

Este build prepara un runtime del scraper con `node_modules`, Chromium de Playwright y una copia de Node.js. El resultado queda en `dist/offline/<plataforma>/` con el ejecutable y `offline-runtime/`, y tambien se genera un `.zip` distribuible en la misma carpeta padre. Ese paquete no necesita Node.js/npm instalado en la maquina destino.

En Windows tambien puede generarse un paquete ligero:

```powershell
python scripts/build_lite_package_windows.py
```

El resultado se guarda en `dist/lite/windows-amd64/`. Esta compilación incluye
Node.js, las dependencias del rastreador y Chromium de Playwright en
`offline-runtime/`, pero no incluye la caché de taxonomías. Hay que extraer
todo el ZIP, no solo el ejecutable. La comprobación de la web del BdE necesita
Internet, pero no instala Node.js, npm ni Chromium en el equipo de destino.

Si falla, abre **Ver error → Copiar detalles** junto a **Comprobar** en la
pantalla de bienvenida. El diagnóstico indica en qué fase falló y, si un
proceso externo devolvió un error, su código de salida y sus últimas líneas.

En paquetes Lite anteriores que no incluyan `offline-runtime/` (por ejemplo,
Windows 0.1.19), instala Node.js LTS con npm y vuelve a abrir la aplicación.
El primer rastreo instalará las dependencias y descargará Chromium en
`%USERPROFILE%\.bde_xbrl_editor\playwright-browsers`.

Por defecto no copia el directorio local `cache/`, porque puede ser muy grande. Si se necesita un paquete tambien offline para taxonomias ya cacheadas, usar:

```bash
python scripts/build_offline_package.py --include-cache
```

## Runner de conformidad XBRL

El proyecto incluye un runner CLI para validar el procesador contra suites de conformidad XBRL.

Ejecutar todas las suites disponibles:

```bash
python -m bde_xbrl_editor.conformance
```

Ejecutar una suite concreta:

```bash
python -m bde_xbrl_editor.conformance --suite xbrl21
python -m bde_xbrl_editor.conformance --suite dimensions
python -m bde_xbrl_editor.conformance --suite formula
python -m bde_xbrl_editor.conformance --suite table-linkbase
```

Generar un informe JSON:

```bash
python -m bde_xbrl_editor.conformance --suite xbrl21 --verbose --output-file report.json
```

Las suites bloqueantes son XBRL 2.1, Dimensions 1.0 y Formula 1.0. La suite Table Linkbase 1.0 se trata como informativa porque la version objetivo de la aplicacion implementa Table Linkbase PWD, que es la variante usada por BDE, si bien se ha intentado dar soporte a la version 1.0 también para pasar todas las pruebas de la conformance suite.

Los datos reales de conformidad se esperan bajo `conformance/`. Para uso manual del runner, puede crearse una estructura compatible con enlaces simbolicos:

```bash
mkdir -p tests/conformance/suite-data
ln -sfn "$(pwd)/conformance/XBRL-CONF-2025-07-16" tests/conformance/suite-data/xbrl-2.1
ln -sfn "$(pwd)/conformance/XBRL-XDT-CONF-2025-09-09" tests/conformance/suite-data/dimensions-1.0
ln -sfn "$(pwd)/conformance/table-linkbase-conformance-2024-12-17" tests/conformance/suite-data/table-linkbase-1.0
ln -sfn "$(pwd)/conformance/formula-conformance-2022-07-21" tests/conformance/suite-data/formula-1.0
```

Tambien se pueden ejecutar las pruebas de integracion, que preparan esos enlaces dinamicamente:

```bash
python -m pytest tests/integration/conformance/ -v -m "not slow"
```

## Estructura del proyecto

```text
.
├── docs/
│   ├── Documentacion-TFM.pdf
│   ├── xbrl-processor-prd.md
│   └── conformance-xbrl21-validator-roadmap.md
├── specs/
│   ├── 001-taxonomy-loading-cache/
│   ├── 002-xbrl-instance-creation/
│   ├── 003-table-rendering-pwd/
│   ├── 004-instance-editing/
│   ├── 005-instance-validation/
│   └── 006-conformance-suite-runner/
├── src/
│   └── bde_xbrl_editor/
│       ├── conformance/
│       ├── instance/
│       ├── table_renderer/
│       ├── taxonomy/
│       ├── taxonomy_catalog/
│       ├── ui/
│       └── validation/
├── test_data/
├── tests/
│   ├── integration/
│   └── unit/
├── pyproject.toml
├── run.bat
├── run.sh
└── README.MD
```

### Modulos principales

`taxonomy/`: descubrimiento DTS, resolucion de esquemas, cache, modelos de conceptos, etiquetas, linkbases y dimensiones.

`taxonomy_catalog/`: modelos y utilidades para cargar, filtrar, ordenar y detectar cambios en el catalogo de taxonomias BDE; incluye el wrapper Python y el scraper TypeScript/Playwright.

`instance/`: modelos de instancias XBRL, contextos, unidades, hechos, filing indicators, parser, serializer, factory, editor y validacion de tipos.

`table_renderer/`: motor de layout de tablas, modelos de cabeceras/celdas, mapeo de hechos y formateo de valores para vistas tabulares.

`validation/`: validadores estructurales, dimensionales, de relaciones, calculo y formulas; modelos de resultados y exportacion de informes.

`conformance/`: parser, executor, runner y reporters para suites de conformidad XBRL.

`ui/`: ventana principal, tema visual, dialogos y widgets PySide6 para carga, edicion, tablas, paneles de informacion y validacion.

## Funcionalidades principales

### Carga de taxonomias

- Apertura de taxonomias XBRL desde entry points locales.
- Resolucion de imports, includes y referencias a linkbases.
- Cache de estructuras de taxonomia ya cargadas.
- Procesamiento de linkbases de etiquetas estandar y genericas.
- Procesamiento de linkbases de presentacion, calculo, definicion, tablas y formulas.
- Soporte para metadatos de taxonomia, idiomas declarados y etiquetas por rol.

### Catalogo BDE

- Carga de informacion de taxonomias del Banco de Espana.
- Scraper TypeScript/Playwright incluido y ejecutable desde `bde-xbrl-catalog-scrape`.
- Agrupacion por categoria, estado y linea temporal.
- Filtrado por taxonomias vigentes y no vigentes.
- Deteccion de recursos actualizados desde la ultima revision.

### Comprobar paquetes del BdE al iniciar

En **Settings → Taxonomy cache**, activa **Check BdE packages at startup**
(desactivado por defecto). Este modo sustituye el chequeo automático del catálogo
completo y la descarga de paquetes al arrancar: solo consulta las cabeceras de
los paquetes oficiales ZIP/7z en segundo plano. **Comprobar** sigue disponible
para revisar el catálogo completo manualmente.

Tras instalar un paquete, **Ver qué ha cambiado…** abre el informe de archivos
añadidos, modificados y eliminados, agrupados por carpeta. También puedes abrirlo
más tarde desde **Settings → Historial de paquetes del BdE…**. Cada instalación
deja un informe JSON fechado en `package-history/` dentro de la carpeta ZIP / 7z.
La comparación usa el tamaño descomprimido y el CRC de cada archivo, no los
metadatos del contenedor. No conserva otra copia del paquete ni modifica la caché
descomprimida. Si el paquete anterior no está disponible o no se puede comparar,
el informe lo indica en vez de presentar la primera instalación como cambios.

En **Global resources** se muestra la fecha comunicada por el BdE, o la última
comprobación si el servidor no da una fecha. **Actualizar paquetes del BdE…**
indica que hay paquetes pendientes y pide confirmación antes de descargarlos.
Si estás sin conexión, conserva la caché y los datos de la última comprobación.
La descarga no extrae ni sobrescribe la caché de carpetas. Una copia que no
tenga registro previo y coincida en tamaño establece una referencia inicial:
eso no certifica que sus bytes coincidan con los del servidor.

### Leer operandos de validación

En **VAL**, selecciona una regla para ver sus operandos en filas plegables.
Los datos muestran la etiqueta del concepto cuando está disponible. Despliega
una fila para ver los filtros, el periodo, la unidad y el valor alternativo;
**Ver detalles técnicos** muestra los identificadores originales. También se
distinguen las variables calculadas y los parámetros. **Copiar** conserva
la fórmula original e **Ir a la tabla** mantiene la navegación de la regla.

### Creacion y edicion de instancias

En la primera pantalla de **New Instance…**, indica la entidad presentada,
es decir, la entidad cuyos datos se declaran. En taxonomías del BdE puedes
indicar también **Presenter Entity**, un código separado de cuatro dígitos
como `0001`. Se guarda como `EntidadPresentadora` en el preámbulo, con un
contexto de tipo instante a la fecha de cierre de la declaración.

Al crear o editar una instancia, las casillas con un contexto dimensional no
admitido se muestran en gris, sin recuadro azul con el ID, y no son editables.
Si abres una instancia antigua con hechos dimensionalmente inválidos, el editor
avisa y conserva los datos originales, sin corregirlos ni eliminarlos automáticamente.

Para una instancia de prueba, marca **Fill with silver test values**.
El editor recorre los estados seleccionados y sus cortes dimensionales
compatibles, sin inventar claves de ejes abiertos. Usa el ID de casilla
cuando es compatible con el tipo, y anota los valores alternativos,
los hechos compartidos y las omisiones. Se guarda un CSV `*_cells.csv`
junto al XBRL, con estado, fila, columna, ID de casilla y valor asignado.
Las casillas omitidas conservan su ID en el CSV para poder localizar el motivo,
pero no generan ningún hecho. Si usas Excel, importa `cell_id` como texto para
conservar los ceros iniciales. Los datos silver no son aptos para presentar al BdE.

- Wizard para crear nuevas instancias XBRL.
- Definicion de entidad, periodo, dimensiones y ubicacion de guardado.
- Apertura de instancias existentes.
- Edicion de hechos desde tablas renderizadas.
- Preservacion de hechos huerfanos cuando la instancia contiene conceptos no presentes en la taxonomia cargada.
- Guardado y guardado como XML/XBRL.

### Comprobar la ubicación de hechos

Con una instancia abierta, elige **Check fact placement…** desde el botón
**Validate** o el menú **Validation**. El informe se abre en la pestaña
**Fact placement** del panel inferior, junto a **Validation**. El botón
**Validate** de la pestaña también permite ejecutar o repetir la comprobación. El
panel distingue los hechos que el visor no muestra, los conceptos no
reconocidos y los hechos visibles solo en una casilla dimensionalmente
inválida. Incluye los datos del contexto y el XML original si está disponible.
Puedes ir a la casilla comprobada o, si no hay casilla, al estado candidato.
Los cortes no revisados se indican en el resumen. No altera la instancia ni
sustituye a la validación XBRL.

### Comprobar una instancia silver

Solo para instancias de prueba silver, elige **Check silver values…** en el
botón **Validate** o el menú **Validation**. El informe se abre en la pestaña
**Silver values** del mismo panel inferior. También puedes ejecutarlo desde
el botón **Validate** de esa pestaña. El
informe revisa las casillas rellenables de los estados declarados, excluye
los estados con ejes abiertos que el generador no rellena y permite ir a la
casilla señalada. Muestra valores ausentes, distintos o no verificables. Para
las alternativas y los datos compartidos utiliza el CSV `*_cells.csv`
de la misma instancia si está disponible. Conserva los ceros en los códigos
de texto; en campos numéricos compara los números, no su formato. La marca
solo vale para la sesión y no se guarda en el XBRL.

### Renderizado de tablas

- Descubrimiento de tablas definidas en la taxonomia.
- Calculo de layout para filas, columnas y ejes Z.
- Cabeceras multinivel y coordenadas dimensionales por celda.
- Mapeo de hechos de la instancia a celdas renderizadas.
- Distincion de celdas vacias, celdas con valores y duplicados.
- Preferencia de idioma para etiquetas de tabla.

### Validacion

- Validacion estructural XBRL.
- Validacion de tipos de datos de hechos.
- Validacion dimensional contra hipercubos, dimensiones y miembros permitidos.
- Validacion de calculo mediante relaciones summation-item.
- Validacion essence-alias.
- Evaluacion de assertions de Formula 1.0 con soporte XPath 2.0 mediante elementpath.
- Panel de resultados con severidades, mensajes, navegacion a celdas y exportacion.

### Arquitectura testable

- Las capas core (`taxonomy/`, `instance/`, `validation/`, `table_renderer/`) no dependen de PySide6.
- Los modelos de dominio principales se definen como dataclasses inmutables.
- Los validadores no propagan excepciones al usuario: devuelven findings o informes de validacion.
- Los valores de hechos se almacenan como `str` para evitar perdida de precision.

## Convenciones tecnicas

- Los valores de hechos XBRL se almacenan siempre como `str`; no se usan `float` para importes o decimales.
- Los QNames internos usan notacion Clark: `{namespace}local_name`.
- Los modelos de dominio son inmutables cuando representan estructuras ya construidas.
- La UI PySide6 queda aislada en `src/bde_xbrl_editor/ui/`.
- La variante de Table Linkbase prioritaria es PWD, por compatibilidad con BDE.
- Los errores de validacion se reportan como `ValidationFinding` en lugar de interrumpir el flujo.

## Entrega TFM

Documentacion: este archivo `README.MD`.

Codigo fuente: pendiente de completar con la URL del repositorio publico o privado.

```text
URL del codigo: [https://github.com/dedalosl/bde_xbrl_editor](https://github.com/dedalosl/bde_xbrl_editor)
```

Despliegue o publicacion: al tratarse de una aplicacion de escritorio, la ejecucion principal es local mediante los comandos documentados en la seccion de ejecucion. Si se publica un instalador, release o artefacto descargable, debe indicarse aqui.

```text
URL de despliegue/publicacion: PENDIENTE_DE_COMPLETAR
```

Slides de presentacion: pendiente de completar con la URL de Google Slides, PowerPoint, Canva o con el archivo de presentacion incluido en el repositorio.

```text
URL de slides: PENDIENTE_DE_COMPLETAR
```

## Licencia

Pendiente de definir.

### Caché de taxonomías en ZIP y 7z (experimental)

La comprobación del catálogo descarga en segundo plano las revisiones de los
paquetes oficiales que distribuye el BdE. Detecta el formato por el contenido,
aunque el servidor entregue un 7z con nombre `.zip`. Valida tamaño, rutas e
integridad antes de sustituir el paquete original. El panel del catálogo
distingue los paquetes actualizados de los pendientes. Un fallo no borra el
paquete anterior ni toca la caché descomprimida.

- **Paquetes gestionados:** `es-bde.zip`, `es-bde-aux.zip` y `eu-eurofiling.zip`.
  Se guardan en `taxonomy-zips/`, al lado de la carpeta de caché activa. Si no
  se encuentra ninguna carpeta de caché, se usa `~/.bde_xbrl_editor/taxonomy-zips/`.
  Con la ubicación automática, el editor puede seguir leyendo un paquete en
  la ruta anterior hasta que haya una copia en la nueva. Los paquetes de EBA
  y SRB no se descargan automáticamente.
- **Modo de caché:** en **Settings → Taxonomy cache**, conserva **Local folders
  (standard)** o elige **ZIP / 7z archives + local folders**. Solo este segundo
  modo usa los archivos comprimidos. Al guardar este modo (o iniciar el editor
  con él activado), los tres paquetes oficiales que falten se descargan en segundo
  plano desde el BdE con sus nombres exactos. No requieren mapeo manual. La
  barra de estado distingue la descarga, la verificación y la preparación del
  índice de los 7z. Los archivos 7z ya guardados que aún no tengan índice se
  preparan también en segundo plano. Si alguna fase falla, las carpetas siguen
  disponibles y puedes reintentar guardando los ajustes de nuevo.
- **Mapeo manual:** en **Settings → URL-to-Path Catalog**, asigna la URL base
  a una carpeta con **Folder…** o a un ZIP o 7z con **Archive…**. Se consultan
  primero los mapeos explícitos, luego los paquetes gestionados y por último las
  carpetas de caché. Los archivos comprimidos anidados no se abren automáticamente.
- Un 7z sólido no permite leer un XSD aislado con la misma rapidez que un ZIP.
  La aplicación conserva el 7z original y prepara una copia ZIP interna reutilizable
  por revisión, sin crear un árbol descomprimido en disco. Solo los miembros que
  necesita el motor XBRL se extraen a una ubicación temporal. Las importaciones
  pueden atravesar carpetas, ZIP y 7z sin acceso a la red.

Referencia oficial del esquema de directorios: [Manual de carga del BdE](https://www.bde.es/f/webbde/INF/C3626/Taxonomias/Manual_carga_taxonomias_xbrl_v1.pdf).

Las tablas se abren primero en el editor. Las reglas de validación se cargan en segundo plano, incluso cuando hay pocos archivos de fórmulas. Espera al aviso de que las reglas están listas antes de iniciar la validación.

#### Variables de entorno de la caché

No es obligatorio definirlas para usar el editor. Puedes elegir las carpetas
**ZIP / 7z folder** y **Persistent cache folder** en **Settings → Taxonomy cache**.

| Variable | Qué configura | Si no está definida |
| --- | --- | --- |
| `BDE_XBRL_ZIP_CACHE_DIR` | Carpeta donde se leen y descargan los ZIP/7z gestionados. | Se usa el ajuste **ZIP / 7z folder**. Si está vacío, el editor busca `taxonomy-zips/` junto a la caché activa. |
| `BDE_XBRL_MEMORY_CACHE_MIB` | Presupuesto estimado en MiB para las taxonomías y reglas de la sesión. El valor `0` desactiva la reutilización en memoria. | 512 MiB y un máximo de cinco taxonomías. |
| `BDE_XBRL_PARSED_CACHE_DIR` | Carpeta de la caché SQLite de taxonomías y reglas ya procesadas. Requiere el modo sin conexión. | Se usa el ajuste **Persistent cache folder**. Si está vacío, la caché persistente está desactivada. |
| `BDE_XBRL_CACHE_DIR` | Carpeta de taxonomías descomprimidas que se consulta antes de las demás carpetas de caché. | El editor busca las carpetas `cache/` en sus ubicaciones habituales. |

> **Prioridad:** si una variable de entorno está definida con un valor no
> vacío al iniciar el editor, prevalece sobre la ruta correspondiente guardada
> en Ajustes. Para volver a usar la ruta guardada, elimina esa variable del
> entorno de lanzamiento y reinicia el editor. Cambiar una ruta no mueve los
> archivos existentes ni cambia los mapeos manuales de URL.

Para ejemplos de definición en macOS, Linux y Windows, consulta la
[guía de la caché persistente](docs/persistent-taxonomy-cache.md).
