"""Cuentas del equipo desde la terminal (la contraseña se escribe sin mostrarse y se guarda cifrada).

    python -m appresso_food.equipo crear correo@dominio.com admin "Nombre Apellido"
    python -m appresso_food.equipo contrasena correo@dominio.com
    python -m appresso_food.equipo lista

En Docker:  docker compose exec app python -m appresso_food.equipo crear ...
"""

import getpass
import sys

from appresso_food.api import auth
from appresso_food.nucleo import storage


def _pedir_contrasena() -> str:
    while True:
        contrasena = getpass.getpass("Contraseña nueva: ")
        problema = auth.problema_contrasena(contrasena)
        if problema:
            print(problema)
        elif getpass.getpass("Repítela: ") != contrasena:
            print("No coinciden.")
        else:
            return contrasena


def main(args) -> int:
    storage.init_db()
    if args[:1] == ["lista"]:
        for fila in storage.get_users():
            login = storage.user_for_login(fila[2])
            print(f"{fila[0]:>3}  {fila[3]:<11} {'activo' if fila[4] else 'inactivo':<9} {'con contraseña' if login[5] else 'sin contraseña':<15} {fila[2]}")
        return 0
    if len(args) >= 3 and args[0] == "crear":
        email, rol, nombre = args[1], args[2], " ".join(args[3:]) or args[1].split("@")[0]
        if rol not in auth.ROLES_EQUIPO:
            print(f"Rol inválido. Use uno de: {', '.join(auth.ROLES_EQUIPO)}")
            return 2
        if storage.user_for_login(email):
            print("Ese correo ya existe. Para cambiar su contraseña: python -m appresso_food.equipo contrasena", email)
            return 2
        user_id = storage.create_user(nombre, email, rol, True)
        storage.set_password(user_id, auth.cifrar(_pedir_contrasena()))
        print(f"Cuenta creada: {email} ({auth.NOMBRE_ROL[rol]}). Entre en /admin/login")
        return 0
    if len(args) == 2 and args[0] == "contrasena":
        fila = storage.user_for_login(args[1])
        if fila is None:
            print("No existe ese correo.")
            return 2
        storage.set_password(fila[0], auth.cifrar(_pedir_contrasena()))
        print("Contraseña actualizada; las sesiones abiertas de esa cuenta se cerraron.")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
