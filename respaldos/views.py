import datetime
import sqlite3
from django.conf import settings
from django.shortcuts import redirect
from django.http import HttpResponse
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from usuarios.decorators import encargado_ti_requerido

@login_required
@encargado_ti_requerido
def generar_respaldo(request):
    """
    Genera un respaldo SQL completo de la base de datos SQLite.
    """
    now = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    filename = f"respaldo_sqlite_{now}.sql"

    try:
        # 1. Obtener la ruta del archivo db.sqlite3 desde settings
        db_path = str(settings.DATABASES['default']['NAME'])

        # 2. Conectar directamente a la base de datos usando sqlite3 nativo
        # (No usamos connection.cursor de Django porque necesitamos iterdump)
        con = sqlite3.connect(db_path)
        
        # 3. Generar el dump (iterdump genera las sentencias SQL DROP, CREATE e INSERT)
        dump_lines = []
        for line in con.iterdump():
            dump_lines.append(f"{line}\n")
        
        con.close()
        
        dump_content = "".join(dump_lines)

        messages.success(request, "Respaldo generado correctamente y descargado.")

        # 4. Preparar la descarga
        response = HttpResponse(dump_content, content_type='application/sql')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

    except Exception as e:
        print(f"Error backup: {e}") # Para ver en logs
        messages.error(request, f"Error generando respaldo: {str(e)}")
        return redirect('app:home')