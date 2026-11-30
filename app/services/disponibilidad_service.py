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


def normalizar_recurso(valor) -> str:
    """
    Código del recurso sin guiones, espacios, puntos, tildes ni otros caracteres especiales,
    en mayúsculas: 'BOLM-408', ' bolm 408 ', 'BOLM_408' y 'BOLM408' quedan 'BOLM408'.
    """
    return _clave(valor)


def es_recurso_indicador(recurso_norm: str) -> bool:
    return recurso_norm.startswith(PREFIJO_INDICADOR)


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


def leer_exporte_sede(archivo):
    """
    Lee el exporte de actividades de una sede.
    Retorna (fecha, recursos, resumen) donde recursos = {recurso_norm: {...}}.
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
    fecha = fechas.pop()

    # Validador de códigos: se normaliza el recurso y solo quedan los que empiezan por BOL.
    df["_rec"] = df[c_rec].map(normalizar_recurso)
    omitidos = {}
    for r in df.loc[~df["_rec"].map(es_recurso_indicador), "_rec"].unique():
        _registrar_omitido(omitidos, r or "VACIO")
    normalizados = sorted({f"{str(o).strip()} → {n}" for o, n in zip(df[c_rec], df["_rec"])
                           if str(o).strip() != n and es_recurso_indicador(n)})
    df = df[df["_rec"].map(es_recurso_indicador)]
    if df.empty:
        raise ArchivoInvalido(f"no tiene recursos que empiecen por {PREFIJO_INDICADOR}")

    total = len(df)
    estado = df[c_estado].map(_clave)
    tipo = df[c_tipo].map(_clave)
    excl_estado = estado.isin(ESTADOS_EXCLUIDOS)
    excl_tipo = tipo.map(lambda t: t.startswith(TIPOS_EXCLUIDOS_PREFIJO))
    validas = df[~excl_estado & ~excl_tipo]

    recursos = {}
    for rec in df["_rec"].unique():
        recursos[rec] = {"recurso": rec, "actividades": 0, "minutos": 0, "inicio": None, "fin": None}
    for _, fila in validas.iterrows():
        r = recursos[fila["_rec"]]
        r["actividades"] += 1
        if c_dur is not None:
            r["minutos"] += _minutos(fila[c_dur])
        ini = str(fila[c_ini]).strip() if c_ini is not None and pd.notna(fila[c_ini]) else None
        fin = str(fila[c_fin]).strip() if c_fin is not None and pd.notna(fila[c_fin]) else None
        if ini and (r["inicio"] is None or ini < r["inicio"]):
            r["inicio"] = ini
        if fin and (r["fin"] is None or fin > r["fin"]):
            r["fin"] = fin

    resumen = {
        "filas_total": int(total),
        "excluidas_estado": int(excl_estado.sum()),
        "excluidas_tipo": int((excl_tipo & ~excl_estado).sum()),
        "actividades_validas": int(len(validas)),
        "omitidos_exporte": omitidos,
        "normalizados_exporte": normalizados,
    }
    return fecha, recursos, resumen


def leer_plan_neo(archivo, fecha: date):
    """
    Lee el Plan Diario NEO para la fecha indicada (busca en todas las hojas las filas cuya
    columna FECHA coincide). Solo quedan los recursos que empiezan por BOL.
    Retorna (plan, info) con plan = {SEDE: {recurso_norm: {...}}} e
    info = {SEDE: {"omitidos": {prefijo: [recursos]}, "normalizados": [...]}}.
    """
    hojas = _leer_excel(archivo, sheet_name=None)
    plan = {s: {} for s in SEDES}
    info = {s: {"omitidos": {}, "normalizados": set()} for s in SEDES}
    fechas_encontradas = set()
    hoja_valida = False

    for nombre_hoja, df in hojas.items():
        if df.empty:
            continue
        c_sede = _buscar_columna(df, "SEDE", obligatoria=False)
        c_rec = _buscar_columna(df, "RECURSO-CUADRILLA", obligatoria=False)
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
            if sede not in plan:
                continue

            def _txt(col):
                return str(fila[col]).strip() if col is not None and pd.notna(fila[col]) else ""

            original = str(fila[c_rec]).strip()
            rec = normalizar_recurso(original)
            if not es_recurso_indicador(rec):
                _registrar_omitido(info[sede]["omitidos"], rec or "VACIO")
                continue
            if original != rec:
                info[sede]["normalizados"].add(f"{original} → {rec}")

            plan[sede][rec] = {
                "recurso": rec,
                "tipo_brigada": _txt(c_tipo),
                "hora_llegada": _txt(c_hora)[:5],
                "placa": _txt(c_placa),
                "observacion": _txt(c_obs),
                "hoja": nombre_hoja,
            }

    if not hoja_valida:
        raise ArchivoInvalido("no tiene ninguna hoja con las columnas SEDE y RECURSO-CUADRILLA")
    if not any(plan.values()):
        disponibles = ", ".join(sorted(f.strftime("%d/%m/%Y") for f in fechas_encontradas)) or "ninguna"
        raise ArchivoInvalido(
            f"no tiene recursos {PREFIJO_INDICADOR} programados para el {fecha.strftime('%d/%m/%Y')} "
            f"(fechas en el archivo: {disponibles})")
    for s in SEDES:
        info[s]["normalizados"] = sorted(info[s]["normalizados"])
    return plan, info


# ── cálculo y validación ─────────────────────────────────────────────────────

def detectar_sede_cruzada(sede: str, recursos: dict, plan: dict):
    """Si los recursos del archivo coinciden más con otra sede del plan, devuelve esa sede."""
    propios = len(set(recursos) & set(plan.get(sede, {})))
    for otra in SEDES:
        if otra != sede and len(set(recursos) & set(plan.get(otra, {}))) > propios:
            return otra
    return None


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
            "horas": round((r["minutos"] if r else 0) / 60, 2),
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
