# usuarios/views.py

import random
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import login, logout, get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.hashers import make_password
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes
from django.core.mail import send_mail
from django.contrib.sites.shortcuts import get_current_site
from django.conf import settings
from django.contrib import messages
from django.http import JsonResponse, HttpRequest
from django.template.loader import render_to_string
from django.db.models import Q

# Importaciones locales
from .forms import RegistroUsuarioForm, EditarUsuarioForm, ResetPasswordRUTForm
from .models import Usuario, AuditoriaLogin, CodigoLogin
from .decorators import encargado_ti_requerido

# --- UTILIDADES ---

def get_client_ip(request: HttpRequest):
    """Obtiene la IP del cliente (compatible con proxies)"""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0]
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip

def registrar_login(request, usuario, exitoso=True, razon_fallo=''):
    """Registra el intento de login en la auditoría"""
    try:
        session_key = request.session.session_key if request.session.session_key else None
        
        AuditoriaLogin.objects.create(
            usuario=usuario,
            tipo_evento='login' if exitoso else 'login_fallido',
            direccion_ip=get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
            session_key=session_key,
            nombre_usuario=usuario.username if usuario else request.POST.get('username', ''),
            exitoso=exitoso,
            razon_fallo=razon_fallo
        )
    except Exception as e:
        print(f"Error registrando auditoría login: {e}")

def registrar_logout(request):
    """Registra el logout en la auditoría"""
    try:
        if request.user.is_authenticated:
            session_key = request.session.session_key if request.session.session_key else None
            
            AuditoriaLogin.objects.create(
                usuario=request.user,
                tipo_evento='logout',
                direccion_ip=get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
                session_key=session_key,
                exitoso=True
            )
    except Exception as e:
        print(f"Error registrando auditoría logout: {e}")

def _filtrar_usuarios_queryset(queryset, query):
    """Helper para filtrar usuarios por búsqueda (evita repetir código)"""
    if query:
        return queryset.filter(
            Q(rut__icontains=query) |
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(email__icontains=query) |
            Q(rol__icontains=query)
        )
    return queryset

# --- VISTAS DE AUTENTICACIÓN ---

def registro_view(request):
    """Vista de auto-registro de usuarios"""
    if request.user.is_authenticated:
        return redirect('app:home')
    
    if request.method == 'POST':
        form = RegistroUsuarioForm(request.POST)
        if form.is_valid():
            user = form.save()
            messages.success(
                request,
                f'Cuenta creada exitosamente. Bienvenido {user.get_full_name()} como {user.get_rol_display()}'
            )
            login(request, user)
            return redirect('app:home')
    else:
        form = RegistroUsuarioForm()
    
    return render(request, 'usuarios/registro.html', {'form': form})

def login_view(request):
    # 1. Si ya está logueado, redirigir al home
    if request.user.is_authenticated:
        return redirect('app:home')

    # 2. Procesar el formulario solo si es POST
    if request.method == 'POST':
        username = request.POST.get('username', '').replace('.', '').replace('-', '')
        password = request.POST.get('password')

        try:
            user = Usuario.objects.get(username=username)
        except Usuario.DoesNotExist:
            messages.error(request, 'RUT o contraseña incorrectos.')
            return render(request, 'usuarios/login.html')

        if not user.check_password(password):
            registrar_login(request, user, exitoso=False, razon_fallo='Contraseña incorrecta')
            messages.error(request, 'RUT o contraseña incorrectos.')
            return render(request, 'usuarios/login.html')

        if not user.is_active:
            messages.error(request, 'Cuenta desactivada.')
            return render(request, 'usuarios/login.html')

        # === INICIO LÓGICA QR (BYPASS 2FA) ===
        next_url = request.POST.get('next') or request.GET.get('next') or ''
        
        # Rutas que no pedirán código de correo
        rutas_exentas_2fa = ['/ficha-qr/', '/ficha-digital/', '/recien-nacidos/ficha-qr/', '/pacientes/ficha-digital/']
        es_acceso_qr = any(ruta in next_url for ruta in rutas_exentas_2fa)

        if es_acceso_qr:
            # Login directo sin código
            login(request, user)
            registrar_login(request, user, exitoso=True)
            messages.success(request, f'Bienvenido(a) {user.first_name}')
            return redirect(next_url)
        # === FIN LÓGICA QR ===

        # Si no es QR, seguimos con el flujo normal de 2FA
        enviar_codigo_login(user)
        request.session['2fa_user_id'] = user.id

        messages.info(request, 'Te enviamos un código a tu correo.')
        
        # Redirigir a verificar código
        response = redirect('usuarios:verificar_codigo')
        if next_url:
            response['Location'] += f'?next={next_url}'
            
        return response

    # 3. Si es GET, mostrar formulario
    return render(request, 'usuarios/login.html')

def enviar_codigo_login(usuario):
    codigo = str(random.randint(100000, 999999))

    CodigoLogin.objects.create(
        usuario=usuario,
        codigo=codigo
    )

    send_mail(
        subject="Código de acceso - Sistema de Trazabilidad",
        message=(
            f"Hola {usuario.get_full_name()},\n\n"
            f"Tu código de acceso es:\n\n"
            f"{codigo}\n\n"
            f"Este código es válido por 5 minutos."
        ),
        from_email=settings.EMAIL_FROM,
        recipient_list=[usuario.email],
        fail_silently=False,
    )

def verificar_codigo(request):
    user_id = request.session.get('2fa_user_id')

    if not user_id:
        return redirect('usuarios:login')

    user = get_object_or_404(Usuario, id=user_id)
    next_url = request.GET.get('next') or request.POST.get('next')

    if request.method == 'POST':
        codigo_ingresado = request.POST.get('codigo')

        try:
            # Usamos latest() para obtener el último código generado
            codigo = CodigoLogin.objects.filter(
                usuario=user,
                codigo=codigo_ingresado,
                usado=False
            ).latest('creado')
            
            if not codigo.es_valido():
                messages.error(request, 'El código ha expirado.')
                return redirect('usuarios:verificar_codigo')
            
            # Código válido
            codigo.usado = True
            codigo.save()

            login(request, user)
            registrar_login(request, user, exitoso=True)

            # Limpiar sesión temporal de 2FA
            if '2fa_user_id' in request.session:
                del request.session['2fa_user_id']

            messages.success(request, f'Bienvenido {user.get_full_name()}')
            
            if next_url:
                return redirect(next_url)
            return redirect('app:home')

        except CodigoLogin.DoesNotExist:
            messages.error(request, 'Código incorrecto.')
            return redirect('usuarios:verificar_codigo')

    return render(request, 'usuarios/verificar_codigo.html', {'next': next_url})

@login_required
def logout_view(request):
    registrar_logout(request)
    logout(request)
    messages.info(request, 'Has cerrado sesión exitosamente')
    return redirect('usuarios:login')

@login_required
def perfil_view(request):
    return render(request, 'usuarios/perfil.html', {'usuario': request.user})

# --- RECUPERACIÓN DE CONTRASEÑA ---

def solicitar_reset_pw(request):
    if request.method == 'POST':
        form = ResetPasswordRUTForm(request.POST)
        if form.is_valid():
            rut = form.cleaned_data['rut'].replace(".", "").upper()

            try:
                user = Usuario.objects.get(rut=rut)
            except Usuario.DoesNotExist:
                user = None

            if user and user.email and user.is_active:
                uid = urlsafe_base64_encode(force_bytes(user.pk))
                token = default_token_generator.make_token(user)
                reset_link = f"http://{request.get_host()}/usuarios/reset/{uid}/{token}/"

                mensaje = (
                    f"Hola {user.get_full_name()},\n\n"
                    f"Has solicitado restablecer tu contraseña.\n"
                    f"Ingrese al siguiente enlace (válido solo una vez):\n\n"
                    f"{reset_link}\n\n"
                    f"Si no solicitaste este cambio, ignora este correo."
                )

                send_mail(
                    "Restablecimiento de Contraseña",
                    mensaje,
                    settings.EMAIL_FROM,
                    [user.email],
                    fail_silently=False # SQLite/Console mail backend no fallará
                )

            messages.info(
                request,
                "Si el RUT está registrado y activo, recibirás un correo con instrucciones."
            )
            return redirect('usuarios:login')
    else:
        form = ResetPasswordRUTForm()

    return render(request, 'usuarios/reset_password_rut.html', {'form': form})

def reset_password_confirm(request, uidb64, token):
    try:
        uid = urlsafe_base64_decode(uidb64).decode()
        user = Usuario.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, Usuario.DoesNotExist):
        user = None

    if user is None or not default_token_generator.check_token(user, token):
        messages.error(request, "El enlace no es válido o ha expirado.")
        return redirect('usuarios:login')

    if request.method == "POST":
        nueva = request.POST.get("password1")
        repetir = request.POST.get("password2")

        if not nueva or not repetir:
            messages.error(request, "Debes completar ambos campos.")
            return redirect(request.path)

        if nueva != repetir:
            messages.error(request, "Las contraseñas no coinciden.")
            return redirect(request.path)

        if len(nueva) < 6:
            messages.error(request, "La contraseña debe tener mínimo 6 caracteres.")
            return redirect(request.path)

        user.password = make_password(nueva)
        user.save()
        messages.success(request, "Contraseña restablecida correctamente.")
        return redirect("usuarios:login")

    return render(request, "usuarios/reset_password_confirm.html", {"user": user})

# --- GESTIÓN DE USUARIOS (ENCARGADO TI) ---

@login_required
@encargado_ti_requerido
def gestion_usuarios(request):
    q = request.GET.get('q', '').strip()
    
    # Base QuerySet: Usuarios no superadmin
    usuarios = Usuario.objects.filter(is_superuser=False).order_by('-date_joined')
    
    # Aplicar filtro usando la función helper
    usuarios = _filtrar_usuarios_queryset(usuarios, q)

    return render(request, 'usuarios/lista_usuarios.html', {
        'usuarios': usuarios,
        'q': q
    })

@login_required
@encargado_ti_requerido
def obtener_usuarios(request):
    """Vista AJAX para buscar usuarios sin recargar"""
    q = request.GET.get('q', '').strip()

    usuarios = Usuario.objects.filter(is_superuser=False)
    usuarios = _filtrar_usuarios_queryset(usuarios, q)

    tabla_html = render_to_string(
        'usuarios/partials/obtener_usuarios.html',
        {'usuarios': usuarios}
    )
    return JsonResponse({'tabla': tabla_html})

@login_required
@encargado_ti_requerido
def crear_usuario_interno(request):
    if request.method == 'POST':
        form = RegistroUsuarioForm(request.POST)
        if form.is_valid():
            user = form.save()

            # Generar token de activación
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            domain = get_current_site(request).domain
            activation_link = f"http://{domain}/usuarios/activar/{uid}/{token}/"

            asunto = "Activación de Cuenta - Sistema de Trazabilidad"
            mensaje = (
                f"Hola {user.get_full_name()},\n\n"
                f"Has sido registrado en el sistema.\n"
                f"Para activar tu cuenta y crear tu contraseña, ingresa al siguiente enlace:\n\n"
                f"{activation_link}\n\n"
                f"⚠️ Este enlace caduca en 24 horas.\n\n"
                f"Si no solicitaste esta cuenta, ignora este mensaje."
            )

            send_mail(
                subject=asunto,
                message=mensaje,
                from_email=settings.EMAIL_FROM,
                recipient_list=[user.email],
                fail_silently=False,
            )

            messages.success(request, "Usuario creado y correo de activación enviado correctamente.")
            return redirect('usuarios:gestion_usuarios')
    else:
        form = RegistroUsuarioForm()

    return render(request, 'usuarios/form_usuario.html', {
        'form': form,
        'titulo': 'Crear Nuevo Usuario',
        'btn_texto': 'Crear Usuario',
        'es_edicion': False
    })

def activar_usuario(request, uidb64, token):
    try:
        uid = urlsafe_base64_decode(uidb64).decode()
        user = Usuario.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, Usuario.DoesNotExist):
        user = None

    if user and default_token_generator.check_token(user, token):
        # Mostramos el form para crear clave
        return render(request, "usuarios/crear_password.html", {
            "uidb64": uidb64,
            "token": token
        })
    else:
        messages.error(request, "El enlace de activación no es válido o ha expirado.")
        return redirect('usuarios:login')
      
def crear_password_activacion(request):
    if request.method == "POST":
        uidb64 = request.POST.get("uidb64")
        token = request.POST.get("token")
        password1 = request.POST.get("password1")
        password2 = request.POST.get("password2")

        try:
            uid = urlsafe_base64_decode(uidb64).decode()
            user = Usuario.objects.get(pk=uid)
        except Exception:
            user = None

        if not user or not default_token_generator.check_token(user, token):
            messages.error(request, "El enlace ya expiró o no es válido.")
            return redirect('usuarios:login')

        if password1 != password2:
            messages.error(request, "Las contraseñas no coinciden.")
            return render(request, "usuarios/crear_password.html", {
                "uidb64": uidb64,
                "token": token
            })

        if len(password1) < 8:
            messages.error(request, "La contraseña debe tener mínimo 8 caracteres.")
            return render(request, "usuarios/crear_password.html", {
                "uidb64": uidb64,
                "token": token
            })

        user.set_password(password1)
        user.is_active = True
        user.save()

        messages.success(request, "Contraseña creada exitosamente. Ahora puedes iniciar sesión.")
        return redirect('usuarios:login')

    return redirect('usuarios:login')

@login_required
@encargado_ti_requerido
def editar_usuario(request, pk):
    usuario = get_object_or_404(Usuario, pk=pk)

    if request.method == 'POST':
        form = EditarUsuarioForm(request.POST, instance=usuario)
        if form.is_valid():
            form.save()
            messages.success(request, f'Usuario {usuario.get_full_name()} actualizado correctamente.')
            return redirect('usuarios:gestion_usuarios')
    else:
        form = EditarUsuarioForm(instance=usuario)

    return render(request, 'usuarios/form_usuario.html', {
        'form': form,
        'titulo': f'Editar Usuario: {usuario.get_full_name()}',
        'btn_texto': 'Guardar Cambios',
        'es_edicion': True,
    })