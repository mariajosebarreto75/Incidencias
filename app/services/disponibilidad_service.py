"""
Cálculo del indicador de Disponibilidad y validación contra el Plan Diario NEO.

Entradas (los 3 archivos que se suben en el módulo):
  - Exporte de actividades de Chaparral (.xlsx)
  - Exporte de actividades de Espinal (.xlsx)
  - Plan Diario NEO (.xlsx, una hoja por día)

Reglas:
  - De los exportes se quitan las actividades con estado "cancelada" o "suspendida"
    y las de tipo Inicio Turno, Alimentación, Fin Turno y Formaciones.
  - Un recurso "trabajó" si le queda al menos una actividad válida.
  - Esperados del día = recursos contratados de la sede × factor
    (1 en día normal, 0,5 domingo o festivo).
  - Disponibilidad = min(trabajaron, esperados) / esperados × 100.
"""
import difflib
import re
import unicodedata
from calendar import monthrange
from datetime import date, datetime, timedelta

import pandas as pd

SEDES = ["CHAPARRAL", "ESPINAL"]

ESTADOS_EXCLUIDOS = {"CANCELADA", "SUSPENDIDA"}
# Se comparan con el tipo normalizado (sin tildes ni símbolos). Los exportes traen
# la tilde dañada ("Alimentaci�n"), por eso se compara por prefijo.
TIPOS_EXCLUIDOS_PREFIJO = ("INICIOTURNO", "ALIMENTACI", "FINTURNO", "FORMACION")

FACTOR_MEDIO_DIA = 0.5

# Solo los recursos cuyo código (ya normalizado) empieza así entran al indicador.
# El Plan NEO trae el 100% de la distribución del contrato (CUAD, TRAF, SILV...) y se omite.
PREFIJO_INDICADOR = "BOL"


class ArchivoInvalido(Exception):
    """Error de formato en un archivo subido; el mensaje se muestra al usuario."""


# ── utilidades de texto ──────────────────────────────────────────────────────

def _clave(valor) -> str:
    """Mayúsculas, sin tildes ni caracteres que no sean letras/números."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    txt = unicodedata.normalize("NFKD", str(valor))
    txt = txt.encode("ascii", "ignore").decode("ascii").upper()
    return re.sub(r"[^A-Z0-9]", "", txt)


_RE_CODIGO = re.compile(r"([A-Z]+)[^A-Z0-9]*(\d+)([A-Z]*)")


def normalizar_recurso(valor) -> str:
    """
    Código del recurso en mayúsculas, sin guiones, espacios, puntos, tildes ni otros
    caracteres especiales: 'BOLM-408', ' bolm 408 ', 'BOLM_408' → 'BOLM408'.

    Toma solo el PRIMER código de la celda (letras + números + letras pegadas, p. ej.
    'BOLM408A') y descarta lo que venga después de un separador, para que
    'BOLM435 135' o 'BOLM-435 / CUAD' queden 'BOLM435' y no se peguen los números.
    """
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    txt = unicodedata.normalize("NFKD", str(valor))
    txt = txt.encode("ascii", "ignore").decode("ascii").upper()
    m = _RE_CODIGO.search(txt)
    if m:
        return m.group(1) + m.group(2) + m.group(3)
    return re.sub(r"[^A-Z0-9]", "", txt)


_RE_INDICADOR = re.compile(rf"{PREFIJO_INDICADOR}[A-Z]*\d+")


def es_recurso_indicador(recurso_norm: str) -> bool:
    """BOL + letras + números. Las cuadrillas con letra al final (BOLM408A, BOLM434A…) no
    reportan en el exporte y quedan fuera del indicador."""
    return bool(_RE_INDICADOR.fullmatch(recurso_norm or ""))


def _registrar_omitido(omitidos: dict, recurso_norm: str):
    """Agrupa los recursos omitidos por su prefijo de letras (CUAD, TRAF, SILV...)."""
    m = re.match(r"[A-Z]+", recurso_norm)
    prefijo = m.group(0) if m else "OTROS"
    omitidos.setdefault(prefijo, [])
    if recurso_norm not in omitidos[prefijo]:
        omitidos[prefijo].append(recurso_norm)


def _buscar_columna(df, nombre, obligatoria=True):
    objetivo = _clave(nombre)
    for col in df.columns:
        if _clave(col) == objetivo:
            return col
    # tolera tildes dañadas: compara ignorando las letras con tilde perdidas
    for col in df.columns:
        if _clave(col).startswith(objetivo[: max(4, len(objetivo) - 3)]):
            return col
    if obligatoria:
        raise ArchivoInvalido(f"no se encontró la columna '{nombre}'")
    return None


def _minutos(valor) -> int:
    """'02:12' → 132."""
    m = re.match(r"^\s*(\d{1,3}):(\d{2})", str(valor or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else 0


def minutos_en_terreno(inicio, fin, respaldo=0) -> int:
    """Finalización − Inicio en minutos ('07:21', '10:54' → 213). Si la actividad
    pasa la medianoche (fin < inicio) suma 24 h. Sin horas usa `respaldo` (Duración)."""
    if not inicio or not fin:
        return respaldo
    i, f = _minutos(inicio), _minutos(fin)
    d = f - i
    return d + 1440 if d < 0 else d


def _leer_excel(archivo, **kwargs):
    try:
        return pd.read_excel(archivo, engine="openpyxl", **kwargs)
    except ArchivoInvalido:
        raise
    except Exception as e:
        raise ArchivoInvalido(f"no se pudo leer el Excel ({e})")


# ── calendario ───────────────────────────────────────────────────────────────

def _pascua(anio: int) -> date:
    a = anio % 19
    b, c = divmod(anio, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    dia = ((h + l - 7 * m + 114) % 31) + 1
    return date(anio, mes, dia)


def _siguiente_lunes(d: date) -> date:
    return d + timedelta(days=(7 - d.weekday()) % 7)


def festivos_colombia(anio: int) -> dict:
    """{fecha: nombre} de los festivos de Colombia (Ley 51 de 1983 / Ley Emiliani)."""
    fijos = {
        date(anio, 1, 1): "Año Nuevo",
        date(anio, 5, 1): "Día del Trabajo",
        date(anio, 7, 20): "Independencia",
        date(anio, 8, 7): "Batalla de Boyacá",
        date(anio, 12, 8): "Inmaculada Concepción",
        date(anio, 12, 25): "Navidad",
    }
    trasladables = {
        date(anio, 1, 6): "Reyes Magos",
        date(anio, 3, 19): "San José",
        date(anio, 6, 29): "San Pedro y San Pablo",
        date(anio, 8, 15): "Asunción de la Virgen",
        date(anio, 10, 12): "Día de la Raza",
        date(anio, 11, 1): "Todos los Santos",
        date(anio, 11, 11): "Independencia de Cartagena",
    }
    p = _pascua(anio)
    festivos = dict(fijos)
    for d, nombre in trasladables.items():
        festivos[_siguiente_lunes(d)] = nombre
    festivos[p - timedelta(days=3)] = "Jueves Santo"
    festivos[p - timedelta(days=2)] = "Viernes Santo"
    festivos[p + timedelta(days=43)] = "Ascensión del Señor"
    festivos[p + timedelta(days=64)] = "Corpus Christi"
    festivos[p + timedelta(days=71)] = "Sagrado Corazón"
    return festivos


def tipo_de_dia(fecha: date):
    """Devuelve (tipo, factor, motivo). Domingo o festivo = medio día de operación."""
    festivos = festivos_colombia(fecha.year)
    if fecha in festivos:
        return "medio", FACTOR_MEDIO_DIA, f"Festivo: {festivos[fecha]}"
    if fecha.weekday() == 6:
        return "medio", FACTOR_MEDIO_DIA, "Domingo"
    return "completo", 1.0, "Día normal"


def factor_total_mes(anio: int, mes: int) -> float:
    """Suma de factores del mes: cuántos 'días completos' de operación tiene."""
    return sum(tipo_de_dia(date(anio, mes, d))[1] for d in range(1, monthrange(anio, mes)[1] + 1))


# ── lectura de archivos ──────────────────────────────────────────────────────
#
# La lectura NO filtra por recurso: guarda las filas con el valor original tal como
# viene en el Excel. Así la pantalla de validación puede corregir códigos y recalcular
# en vivo sin volver a subir los archivos (ver construir()).

def _parse_fecha_exporte(valor):
    if isinstance(valor, (datetime, pd.Timestamp)):
        return valor.date()
    txt = str(valor).strip().split(" ")[0]
    for fmt in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(txt, fmt).date()
        except ValueError:
            continue
    return None


def _txt_celda(fila, col):
    if col is None or pd.isna(fila[col]):
        return ""
    return str(fila[col]).strip()


def leer_exporte_sede(archivo):
    """
    Lee el exporte de actividades de una sede.
    Retorna (fecha, filas) con una fila por actividad:
      {"o": recurso original, "e": excluida por estado, "t": excluida por tipo,
       "m": minutos, "i": inicio, "f": fin}
    """
    df = _leer_excel(archivo)
    if df.empty:
        raise ArchivoInvalido("el archivo no tiene filas")

    c_rec    = _buscar_columna(df, "Recurso")
    c_fecha  = _buscar_columna(df, "Fecha")
    c_estado = _buscar_columna(df, "Estado de actividad")
    c_ini    = _buscar_columna(df, "Inicio", obligatoria=False)
    c_fin    = _buscar_columna(df, "Finalización", obligatoria=False)
    c_dur    = _buscar_columna(df, "Duración", obligatoria=False)

    # El exporte trae dos columnas "Tipo de actividad": la primera dice "Normal" y la
    # segunda el tipo real. Se toma la que no sea solo "Normal".
    cols_tipo = [c for c in df.columns if _clave(c).startswith("TIPODEACTIVIDAD")]
    if not cols_tipo:
        raise ArchivoInvalido("no se encontró la columna 'Tipo de actividad'")
    c_tipo = cols_tipo[-1]
    for c in cols_tipo:
        valores = {_clave(v) for v in df[c].dropna().unique()}
        if valores - {"NORMAL"}:
            c_tipo = c

    df = df[df[c_rec].notna()].copy()
    fechas = {f for f in (_parse_fecha_exporte(v) for v in df[c_fecha].dropna().unique()) if f}
    if not fechas:
        raise ArchivoInvalido("no se pudo leer la columna 'Fecha'")
    if len(fechas) > 1:
        raise ArchivoInvalido(
            "trae actividades de varias fechas (" +
            ", ".join(sorted(f.strftime("%d/%m/%Y") for f in fechas)) +
            "); sube el exporte de un solo día")

    filas = []
    for _, fila in df.iterrows():
        filas.append({
            "o": str(fila[c_rec]).strip(),
            "e": _clave(fila[c_estado]) in ESTADOS_EXCLUIDOS,
            "t": _clave(fila[c_tipo]).startswith(TIPOS_EXCLUIDOS_PREFIJO),
            "m": _minutos(fila[c_dur]) if c_dur is not None else 0,
            "i": _txt_celda(fila, c_ini) or None,
            "f": _txt_celda(fila, c_fin) or None,
        })
    return fechas.pop(), filas


def leer_plan_neo(archivo, fecha: date):
    """
    Lee el Plan Diario NEO y devuelve las filas de la fecha indicada (busca en todas las
    hojas): [{"s": sede, "o": recurso original, "b": brigada, "h": hora llegada,
              "p": placa, "ob": observación, "hoja": hoja}]
    """
    hojas = _leer_excel(archivo, sheet_name=None)
    filas = []
    fechas_encontradas = set()
    hoja_valida = False

    for nombre_hoja, df in hojas.items():
        if df.empty:
            continue
        c_sede = _buscar_columna(df, "SEDE", obligatoria=False)
        c_rec = _buscar_columna(df, "RECURSO-CUADRILLA", obligatoria=False)
        if c_rec is None:   # algunos planes traen la columna solo como "RECURSO"
            c_rec = next((c for c in df.columns if _clave(c) == "RECURSO"), None)
        c_fecha = _buscar_columna(df, "FECHA", obligatoria=False)
        if c_sede is None or c_rec is None:
            continue
        hoja_valida = True
        c_tipo = _buscar_columna(df, "TIPOBRIGADA", obligatoria=False)
        c_hora = _buscar_columna(df, "HORA LLEGADA SEDE", obligatoria=False)
        c_placa = _buscar_columna(df, "PLACA VEHICULO", obligatoria=False)
        c_obs = _buscar_columna(df, "OBSERVACIÓN", obligatoria=False)

        for _, fila in df[df[c_rec].notna()].iterrows():
            f = None
            if c_fecha is not None and pd.notna(fila[c_fecha]):
                f = pd.to_datetime(fila[c_fecha], errors="coerce", dayfirst=True)
                f = f.date() if not pd.isna(f) else None
            if f:
                fechas_encontradas.add(f)
                if f != fecha:
                    continue
            sede = _clave(fila[c_sede])
            if sede not in SEDES:
                continue
            filas.append({
                "s": sede,
                "o": str(fila[c_rec]).strip(),
                "b": _txt_celda(fila, c_tipo),
                "h": _txt_celda(fila, c_hora)[:5],
                "p": _txt_celda(fila, c_placa),
                "ob": _txt_celda(fila, c_obs),
                "hoja": nombre_hoja,
            })

    if not hoja_valida:
        raise ArchivoInvalido("no tiene ninguna hoja con las columnas SEDE y RECURSO-CUADRILLA")
    if not filas:
        disponibles = ", ".join(sorted(f.strftime("%d/%m/%Y") for f in fechas_encontradas)) or "ninguna"
        raise ArchivoInvalido(
            f"no tiene recursos programados para el {fecha.strftime('%d/%m/%Y')} "
            f"(fechas en el archivo: {disponibles})")
    return filas


# ── validación de códigos y armado del cálculo ──────────────────────────────

FUENTE_NEO = "NEO"


def analizar_codigo(original: str) -> dict:
    """
    Diagnóstico del código tal como viene en el archivo:
      auto        → código que propone el validador automático
      sin_codigo  → no se encontró un patrón letras+números
      extra       → la celda tiene más texto además del código (se descartó)
      normalizado → solo se quitaron guiones, espacios o símbolos
    """
    txt = unicodedata.normalize("NFKD", str(original or ""))
    txt = txt.encode("ascii", "ignore").decode("ascii").upper()
    m = _RE_CODIGO.search(txt)
    auto = normalizar_recurso(original)
    extra = bool(m and re.search(r"[A-Z0-9]", txt[:m.start()] + txt[m.end():]))
    return {
        "auto": auto,
        "sin_codigo": m is None,
        "extra": extra,
        "normalizado": (not extra) and str(original).strip() != auto,
    }


def _sugerir(codigo: str, candidatos):
    """Código más parecido del otro archivo (misma base o muy similar)."""
    candidatos = [c for c in candidatos if c != codigo]
    if not candidatos or not codigo:
        return None
    base = re.match(r"[A-Z]+\d+", codigo)
    if base:
        for c in candidatos:
            b = re.match(r"[A-Z]+\d+", c)
            if b and b.group(0) == base.group(0):
                return c
    # mismo número con distinto prefijo (BOLV490 ↔ BOLM490)
    num = re.search(r"\d+", codigo)
    if num:
        mismos = [c for c in candidatos
                  if re.search(r"\d+", c) and re.search(r"\d+", c).group(0) == num.group(0)]
        if len(mismos) == 1:
            return mismos[0]
    parecidos = difflib.get_close_matches(codigo, candidatos, n=1, cutoff=0.8)
    return parecidos[0] if parecidos else None


def construir(datos: dict, correcciones: dict, alias: dict, contratados: dict,
              tipo_forzado: str = None) -> dict:
    """
    Arma el cálculo completo. Para cada valor original del Excel se usa, en este orden:
      1. la corrección manual hecha en la pantalla de validación,
      2. si no hay, la corrección guardada de cargas anteriores (alias),
      3. si no hay, el validador automático.

    datos        = {"fecha": "YYYY-MM-DD", "exportes": {SEDE: filas}, "plan": filas}
    correcciones = {"FUENTE|original": {"codigo": "BOLM408", "excluir": False}}
    alias        = {clave_original: codigo}
    """
    fecha = date.fromisoformat(datos["fecha"])
    catalogo = {}

    def resolver(fuente, sede, original):
        key = f"{fuente}|{original}"
        if key not in catalogo:
            diag = analizar_codigo(original)
            corr = correcciones.get(key) or {}
            ali = alias.get(_clave(original))
            manual = _clave(corr.get("codigo") or "")
            if manual and manual != diag["auto"]:
                codigo, origen = manual, "manual"
            elif ali and ali != diag["auto"] and not corr.get("codigo"):
                codigo, origen = ali, "alias"
            else:
                codigo, origen = diag["auto"], "auto"
            catalogo[key] = dict(
                diag, key=key, fuente=fuente, sede=sede, original=original, veces=0,
                codigo=codigo, origen=origen, excluido=bool(corr.get("excluir")),
                es_bol=es_recurso_indicador(codigo),
            )
        item = catalogo[key]
        item["veces"] += 1
        return item

    recursos = {s: {} for s in SEDES}
    resumenes = {s: {"filas_total": 0, "excluidas_estado": 0, "excluidas_tipo": 0,
                     "actividades_validas": 0, "omitidos_exporte": {}, "omitidos_plan": {},
                     "normalizados_exporte": [], "normalizados_plan": [],
                     "corregidos": []} for s in SEDES}

    for sede in SEDES:
        for fila in datos["exportes"].get(sede, []):
            item = resolver(sede, sede, fila["o"])
            if item["excluido"]:
                continue
            if not item["es_bol"]:
                _registrar_omitido(resumenes[sede]["omitidos_exporte"], item["codigo"] or "VACIO")
                continue
            res = resumenes[sede]
            res["filas_total"] += 1
            r = recursos[sede].setdefault(item["codigo"], {
                "recurso": item["codigo"], "actividades": 0, "minutos": 0,
                "inicio": None, "fin": None, "registradas": 0, "min_terreno": 0, "tiempos": []})
            r["registradas"] += 1
            if fila["e"]:
                res["excluidas_estado"] += 1
                continue
            if fila["t"]:
                res["excluidas_tipo"] += 1
                continue
            res["actividades_validas"] += 1
            r["actividades"] += 1
            r["minutos"] += fila["m"]
            # tiempo en terreno de la actividad = Finalización − Inicio
            dur = minutos_en_terreno(fila["i"], fila["f"], fila["m"])
            r["min_terreno"] += dur
            r["tiempos"].append([fila["i"] or "", fila["f"] or "", dur])
            if fila["i"] and (r["inicio"] is None or fila["i"] < r["inicio"]):
                r["inicio"] = fila["i"]
            if fila["f"] and (r["fin"] is None or fila["f"] > r["fin"]):
                r["fin"] = fila["f"]

    plan = {s: {} for s in SEDES}
    for fila in datos["plan"]:
        sede = fila["s"]
        item = resolver(FUENTE_NEO, sede, fila["o"])
        if item["excluido"]:
            continue
        if not item["es_bol"]:
            _registrar_omitido(resumenes[sede]["omitidos_plan"], item["codigo"] or "VACIO")
            continue
        plan[sede][item["codigo"]] = {
            "recurso": item["codigo"], "tipo_brigada": fila["b"], "hora_llegada": fila["h"],
            "placa": fila["p"], "observacion": fila["ob"], "hoja": fila.get("hoja", ""),
        }

    # Diagnóstico de cada valor: ¿tiene pareja en el otro archivo?
    for item in catalogo.values():
        sede, cod = item["sede"], item["codigo"]
        problemas = []
        if item["sin_codigo"]:
            problemas.append("Sin código reconocible")
        if item["extra"] and item["origen"] == "auto":
            problemas.append("Texto adicional descartado")
        item["sugerencia"] = None
        if not item["excluido"] and item["es_bol"]:
            r = recursos[sede].get(cod)
            if item["fuente"] == FUENTE_NEO:
                if not r:
                    problemas.append("En Plan NEO, no aparece en el exporte")
                    item["sugerencia"] = _sugerir(cod, [c for c in recursos[sede] if c not in plan[sede]])
                elif r["actividades"] == 0:
                    problemas.append("En Plan NEO, sin actividades válidas")
            elif cod not in plan[sede] and r and r["actividades"] > 0:
                problemas.append("Trabajó, no está en el Plan NEO")
                item["sugerencia"] = _sugerir(cod, [c for c in plan[sede] if c not in recursos[sede]])
        item["problemas"] = problemas
        if item["excluido"] or not item["es_bol"]:
            continue
        lista = "normalizados_plan" if item["fuente"] == FUENTE_NEO else "normalizados_exporte"
        if item["original"] != item["codigo"]:
            resumenes[sede][lista].append(f"{item['original']} → {item['codigo']}")
        if item["origen"] in ("manual", "alias"):
            resumenes[sede]["corregidos"].append(
                f"{item['original']} → {item['codigo']}"
                f" ({'manual' if item['origen'] == 'manual' else 'corrección guardada'})")

    sedes = {}
    for s in SEDES:
        res = calcular_sede(s, fecha, recursos[s], plan[s], contratados.get(s, 0), tipo_forzado)
        res["resumen"] = resumenes[s]
        sedes[s] = res

    orden_fuente = {FUENTE_NEO: 0, **{s: i + 1 for i, s in enumerate(SEDES)}}
    items = sorted(catalogo.values(),
                   key=lambda x: (not x["problemas"], x["sede"], orden_fuente[x["fuente"]], x["codigo"]))
    return {
        "fecha": datos["fecha"],
        "sedes": sedes,
        "catalogo": items,
        "total_problemas": sum(1 for x in items if x["problemas"]),
    }


def plan_por_sede_auto(filas_plan) -> dict:
    """Recursos BOL del plan por sede con el validador automático."""
    plan = {s: set() for s in SEDES}
    for f in filas_plan:
        cod = normalizar_recurso(f["o"])
        if es_recurso_indicador(cod):
            plan[f["s"]].add(cod)
    return plan


def detectar_sede_cruzada(sede: str, filas_exporte, plan_auto: dict):
    """Si los recursos del archivo coinciden más con otra sede del plan, devuelve esa sede."""
    recursos = {normalizar_recurso(f["o"]) for f in filas_exporte}
    propios = len(recursos & plan_auto.get(sede, set()))
    for otra in SEDES:
        if otra != sede and len(recursos & plan_auto.get(otra, set())) > propios:
            return otra
    return None


# ── cálculo por sede ─────────────────────────────────────────────────────────

def calcular_sede(sede: str, fecha: date, recursos: dict, plan_sede: dict,
                  contratados: int, tipo_forzado: str = None):
    """Calcula la disponibilidad del día y las alertas de validación de una sede."""
    if tipo_forzado in ("completo", "medio"):
        tipo = tipo_forzado
        factor = 1.0 if tipo == "completo" else FACTOR_MEDIO_DIA
        motivo = "Asignado manualmente"
    else:
        tipo, factor, motivo = tipo_de_dia(fecha)

    trabajaron = {k for k, r in recursos.items() if r["actividades"] > 0}
    esperados = round(contratados * factor, 2)
    cumplidos = min(len(trabajaron), esperados)
    disponibilidad = round(cumplidos / esperados * 100, 2) if esperados else 0.0

    detalle, alertas = [], []
    for clave in sorted(set(recursos) | set(plan_sede)):
        r = recursos.get(clave)
        p = plan_sede.get(clave)
        trabajo = clave in trabajaron
        if p and trabajo:
            estado = "ok"
        elif p and not trabajo:
            estado = "sin_actividad"
            motivo_al = ("aparece en el exporte pero todas sus actividades fueron excluidas"
                         if r else "no aparece en el exporte de la sede")
            alertas.append({"tipo": "sin_actividad", "recurso": p["recurso"],
                            "mensaje": f"{p['recurso']} está en el Plan NEO pero {motivo_al}."})
        elif trabajo and not p:
            estado = "no_en_plan"
            alertas.append({"tipo": "no_en_plan", "recurso": r["recurso"],
                            "mensaje": f"{r['recurso']} trabajó ({r['actividades']} actividades) "
                                       f"pero no está en el Plan NEO enviado."})
        else:
            estado = "sin_actividad_sin_plan"
        detalle.append({
            "recurso": (p or r)["recurso"],
            "en_plan": bool(p),
            "trabajo": trabajo,
            "estado": estado,
            "actividades": r["actividades"] if r else 0,
            "registradas": r.get("registradas", 0) if r else 0,   # todas las filas del exporte
            "horas": round((r["minutos"] if r else 0) / 60, 2),
            "min_terreno": r.get("min_terreno", 0) if r else 0,   # Σ (Finalización − Inicio)
            "tiempos": sorted(r.get("tiempos", []), key=lambda t: t[0]) if r else [],  # [inicio, fin, min]
            "inicio": r["inicio"] if r else None,
            "fin": r["fin"] if r else None,
            "tipo_brigada": p["tipo_brigada"] if p else "",
            "hora_llegada": p["hora_llegada"] if p else "",
            "observacion": p["observacion"] if p else "",
        })

    prioridad = {"sin_actividad": 0, "no_en_plan": 1, "sin_actividad_sin_plan": 2, "ok": 3}
    detalle.sort(key=lambda x: (prioridad[x["estado"]], x["recurso"]))

    if len(plan_sede) != contratados:
        alertas.append({"tipo": "plan_vs_contrato", "recurso": "",
                        "mensaje": f"El Plan NEO tiene {len(plan_sede)} recursos y el contrato "
                                   f"{contratados}."})

    return {
        "tipo_dia": tipo, "motivo_dia": motivo, "factor": factor,
        "recursos_contratados": contratados, "recursos_esperados": esperados,
        "recursos_plan_neo": len(plan_sede), "recursos_trabajaron": len(trabajaron),
        "disponibilidad": disponibilidad, "detalle": detalle, "alertas": alertas,
    }
