"""
Script de importación del CSV histórico de Excesos de Velocidad.
Uso: python importar_excesos.py [ruta_csv]
Por defecto busca "Excesos Velocidad.csv" en el directorio actual.
"""
import csv, sys, re
from datetime import datetime, date as _date
from run import app
from app.extensions import db
from app.models.exceso_velocidad import ExcesoVelocidad


CSV_PATH = sys.argv[1] if len(sys.argv) > 1 else "Excesos Velocidad.csv"

FMTS_DT = [
    "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S",
    "%d-%m-%Y %H:%M",    "%Y-%m-%d %H:%M",
]
FMTS_DATE = ["%d/%m/%Y", "%Y-%m-%d", "%m/%d/%Y"]


def _parse_dt(s):
    s = s.strip()
    for fmt in FMTS_DT:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _parse_date(s):
    s = s.strip()
    for fmt in FMTS_DATE:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def main():
    with app.app_context():
        with open(CSV_PATH, encoding="utf-8-sig") as f:
            reader = csv.DictReader(f, delimiter=";")
            insertados = 0
            errores = 0
            for i, row in enumerate(reader, 1):
                try:
                    fecha = _parse_date(row.get("Fecha", ""))
                    hi    = _parse_dt(row.get("Hora Inicio ", "") or row.get("Hora Inicio", ""))
                    hf    = _parse_dt(row.get("Hora Fin", ""))
                    vel   = None
                    try:
                        vel = int(str(row.get("Velocidad Max", "")).strip())
                    except (ValueError, TypeError):
                        pass

                    exc = ExcesoVelocidad(
                        sede             = (row.get("Sede") or "").strip(),
                        contrato         = (row.get("Contrato") or "").strip(),
                        proceso          = (row.get("Proceso") or "").strip() or None,
                        vehiculo         = (row.get("Vehiculo") or "").strip().upper(),
                        fecha            = fecha or _date.today(),
                        hora_inicio      = hi,
                        hora_fin         = hf,
                        duracion         = (row.get("Duración") or "").strip() or None,
                        velocidad_max    = vel,
                        posicion         = (row.get("Posición") or "").strip() or None,
                        nombre_conductor = (row.get("Nombre") or "").strip() or None,
                        tipo_vehiculo    = (row.get("Tipo de vehiculo") or "").strip() or None,
                        accion_sugerida  = (row.get("Acción Sugerida") or "").strip() or None,
                        envio_evidencia  = (row.get("Envio Evidencia") or "").strip() or None,
                        obs              = (row.get("OBS") or "").strip() or None,
                        accion_tomada    = (row.get("Accion tomada") or "").strip() or None,
                        creado_por       = "importacion_csv",
                    )
                    db.session.add(exc)
                    insertados += 1
                except Exception as e:
                    print(f"[Fila {i}] Error: {e} — {dict(row)}")
                    errores += 1

            db.session.commit()
            print(f"\n✓ Importados: {insertados}  ✗ Errores: {errores}")


if __name__ == "__main__":
    main()
