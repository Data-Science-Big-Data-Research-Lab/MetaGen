"""Tests de regresión de las auditorías: uno por hallazgo reproducible.

Cada test comprueba el comportamiento **correcto**, el que tiene MetaGen desde que se
arregló el hallazgo, y falla con el código de antes del arreglo. Cita el hallazgo que
protege por su identificador (F-xx, A-xx, P-xx), y su sección de
``metagen-auditoria/AUDIT.md`` explica el diagnóstico y el arreglo.

Un hallazgo nuevo que aún no se arregla entra marcado ``xfail(strict=True)``: cuando se
arregla, el test pasa a XPASS, que por el ``strict=True`` pytest cuenta como fallo, y se le
quita el marcador. La suite que debe estar verde es el árbol entero, ``pytest test``.
"""

import copy
import importlib.util
import os
import math
import pathlib
import random
import re
import subprocess
import sys
import threading

import pytest

from metagen.framework import Domain, Solution
from metagen.framework.rng import set_seed


# --------------------------------------------------------------------------
# Dominio: tipos y definiciones
# --------------------------------------------------------------------------


def test_f01_un_real_con_step_cubre_todo_su_dominio():
    set_seed(0)
    dom = Domain()
    dom.define_real("x", -5.0, 5.0, 1.0)
    valores = {round(Solution(dom)["x"], 6) for _ in range(300)}
    assert min(valores) < 0.0, (
        f"un real en [-5, 5] con step 1 solo genera {sorted(valores)}: "
        "los valores negativos y el cero son inalcanzables"
    )


def test_f01_la_rejilla_de_step_arranca_en_el_minimo():
    """F-01, segunda mitad: la rejilla se anclaba en el cero absoluto.

    Redondear a multiplos absolutos de `step` deja fuera el propio minimo del
    dominio cuando este no es multiplo del paso: `[0.05, 0.55]` con `step=0.1`
    solo producia 0.1, 0.2... y nunca 0.05, que es un valor declarado valido.
    """
    set_seed(0)
    dom = Domain()
    dom.define_real("x", 0.05, 0.55, 0.1)
    valores = {round(Solution(dom)["x"], 10) for _ in range(400)}
    assert 0.05 in valores, (
        f"el minimo del dominio es inalcanzable; solo se generan {sorted(valores)}"
    )
    assert valores <= {0.05, 0.15, 0.25, 0.35, 0.45, 0.55}, (
        f"se han generado valores fuera de la rejilla: {sorted(valores)}"
    )


def test_f12_cada_domain_tiene_su_propio_conector():
    assert Domain().get_connector() is not Domain().get_connector()


def test_f12_registrar_un_tipo_no_afecta_a_los_demas_dominios():
    """Lo que de verdad dolia del conector compartido: el conector es el mecanismo
    de extension, y registrar en uno recableaba todos los demas."""
    from metagen.framework.domain import IntegerDefinition
    from metagen.framework.solution.types import Integer

    class EnteroPropio(Integer):
        pass

    con_extension = Domain()
    con_extension.get_connector().register(IntegerDefinition, EnteroPropio, int)

    assert Domain().get_connector().get_type(IntegerDefinition) is Integer


def test_f16_el_mensaje_de_variable_ya_definida_es_legible():
    dom = Domain()
    dom.define_integer("i", 0, 10)
    with pytest.raises(ValueError) as exc:
        dom.define_integer("i", 0, 5)
    mensaje = str(exc.value)
    assert "DEFINITION error" in mensaje, mensaje
    assert "already defined" in mensaje, mensaje


@pytest.mark.parametrize("modo,esperado", [
    ("d_a", "already defined"),
    ("d_n", "not defined"),
    ("d_g", "not a group"),
    ("d_s", "not a structure"),
])
def test_f16_los_cuatro_mensajes_de_definicion_son_legibles(modo, esperado):
    """Los cuatro modos caian en la rama muerta, no solo el de «ya definida»."""
    from metagen.framework.domain.preconditions import Messages

    assert Messages.definition("x", modo) == f"[DEFINITION error] The variable x is {esperado}."


def test_f16_el_mensaje_de_paso_cero_no_lleva_espacio_doble():
    """De la misma familia, senalado al cerrar F-19: `Messages.step_zero` producia
    «The  value must be greater than zero», con dos espacios."""
    from metagen.framework.domain.preconditions import Messages

    for modo in ("i", "r", "s"):
        assert "  " not in Messages.step_zero(modo)


def test_f17_las_categorias_duplicadas_se_rechazan():
    with pytest.raises(ValueError):
        Domain().define_categorical("c", ["a", "b", "a"])


def test_f17_una_sola_categoria_es_valida():
    dom = Domain()
    dom.define_categorical("c", ["solo"])
    assert Solution(dom)["c"] == "solo"


def test_f17_una_sola_categoria_se_puede_mutar():
    """Permitir longitud 1 obliga a proteger `Categorical.mutate`, que elegia entre
    las categorias distintas de la actual y con una sola haria `choice([])`."""
    set_seed(1)
    dom = Domain()
    dom.define_categorical("c", ["solo"])

    solucion = Solution(dom)
    for _ in range(5):
        solucion.mutate()
    assert solucion["c"] == "solo"


@pytest.mark.parametrize("categorias", [
    ["a", "b", "a", "b"],
    ["a", 1],
    [],
], ids=["duplicadas no adyacentes", "tipos mezclados", "lista vacia"])
def test_f17_otras_listas_de_categorias_invalidas_se_rechazan(categorias):
    with pytest.raises(ValueError):
        Domain().define_categorical("c", categorias)


def test_f18_una_estructura_estatica_se_identifica_como_static():
    dom = Domain()
    dom.define_static_structure("v", 3)
    dom.set_structure_to_integer("v", 0, 10)
    definicion = dom.get_core().get("v")
    assert definicion.get_type() == definicion.get_attributes()[0]


# --------------------------------------------------------------------------
# Solution
# --------------------------------------------------------------------------


def test_f14_el_centinela_de_mejor_fitness_es_menor_que_cualquier_objetivo():
    dom = Domain()
    dom.define_integer("i", 0, 10)
    assert Solution(dom, best=True).get_fitness() < -1e300


def test_f15_dos_soluciones_distintas_no_comparten_hash():
    dom = Domain()
    dom.define_integer("i", 0, 10)
    a, b = Solution(dom), Solution(dom)
    a.set("i", 1)
    b.set("i", 9)
    a.set_fitness(3.0)
    b.set_fitness(3.0)
    assert a != b
    assert hash(a) != hash(b)


def test_f15_dos_soluciones_iguales_comparten_hash():
    dom = Domain()
    dom.define_integer("i", 0, 10)
    a, b = Solution(dom), Solution(dom)
    a.set("i", 1)
    b.set("i", 1)
    a.set_fitness(1.0)
    b.set_fitness(2.0)
    assert a == b
    assert hash(a) == hash(b)


def test_f15_una_solucion_con_estructuras_y_grupos_se_puede_hashear():
    """El hash viejo esquivaba los valores por completo. Hashearlos de verdad obliga
    a bajar por listas (Structure) y por sub-soluciones (grupos), que no se hashean
    por si solas."""
    set_seed(2)
    dom = Domain()
    dom.define_static_structure("v", 3)
    dom.set_structure_to_integer("v", 0, 10)
    dom.define_dynamic_structure("w", 1, 4)
    dom.set_structure_to_real("w", -1.0, 1.0)
    dom.define_group("g")
    dom.define_integer_in_group("g", "a", 0, 5)

    solucion = Solution(dom)
    copia = copy.deepcopy(solucion)

    assert solucion == copia
    assert hash(solucion) == hash(copia)


def test_f15_la_lista_tabu_bloquea_una_solucion_ya_prohibida():
    """Donde el invariante roto se convierte en un fallo de verdad: `tools.py` mete la
    lista tabu en un `set` y pregunta `neighbor not in tabu_set`.

    Un vecino con las mismas variables que una solucion prohibida **es** esa solucion
    para `__eq__`, pero con el hash viejo caia en otro cubo si su fitness no coincidia,
    y el `in` respondia que no estaba. La lista tabu dejaba pasar lo que debia bloquear.
    """
    set_seed(3)
    dom = Domain()
    dom.define_integer("i", 0, 10)

    prohibida = Solution(dom)
    prohibida.set("i", 4)
    prohibida.set_fitness(1.0)

    vecino = Solution(dom)
    vecino.set("i", 4)             # las mismas variables
    vecino.set_fitness(5.0)        # distinto fitness

    assert vecino == prohibida
    assert vecino in {prohibida}


# --------------------------------------------------------------------------
# Structure
# --------------------------------------------------------------------------


def _estructura_estatica(longitud=3, semilla=4):
    set_seed(semilla)
    dom = Domain()
    dom.define_static_structure("v", longitud)
    dom.set_structure_to_integer("v", 0, 100)
    return Solution(dom).get("v")


def _estructura_dinamica(minimo=3, maximo=5, semilla=4):
    """Para lo que hace crecer la estructura: una estatica no puede, desde F-38."""
    set_seed(semilla)
    dom = Domain()
    dom.define_dynamic_structure("v", minimo, maximo)
    dom.set_structure_to_integer("v", 0, 100)
    return Solution(dom).get("v")


def test_f05_asignar_un_elemento_conserva_el_valor():
    st = _estructura_estatica()
    st[0] = 42
    assert st[0] == 42


def test_f05_append_conserva_el_valor():
    """Sobre una dinamica con margen: append alarga la estructura, y una estatica no
    admite mas elementos de los que declara (F-38). Lo que se protege es que el
    valor anadido sea el dado y no uno aleatorio."""
    st = _estructura_dinamica()
    assert len(st) < 5
    st.append(7)
    assert st[len(st) - 1] == 7


def test_f05_una_estructura_de_grupos_conserva_el_valor():
    """La vía del dict tenía el mismo _convert, y no la cubría ningún test. Dinamica
    de 2 a 4 grupos, porque append alarga y una estatica no lo admite (F-38)."""
    set_seed(4)
    dom = Domain()
    dom.define_group("g")
    dom.define_integer_in_group("g", "a", 0, 100)
    dom.define_dynamic_structure("v", 2, 4)
    dom.set_structure_to_variable("v", "g")

    st = Solution(dom).get("v")
    assert len(st) < 4
    st.append({"a": 33})
    assert st[len(st) - 1]["a"] == 33


def test_f05_un_tipo_no_soportado_no_entra_en_la_solucion():
    """El mismo `elif <clase>:` de _convert dejaba muerto el raise de Solution.set."""
    set_seed(4)
    dom = Domain()
    dom.define_integer("i", 0, 10)

    with pytest.raises(TypeError):
        Solution(dom).set("i", {1, 2})


def test_f06_set_admite_una_lista_de_builtins():
    st = _estructura_estatica()
    st.set([1, 2, 3])
    assert [st[i] for i in range(3)] == [1, 2, 3]


def test_f06_insert_inserta_en_la_lista():
    """Sobre una dinamica con margen, porque insert alarga la estructura y una
    estatica no lo admite (F-38). Lo que se protege es que inserte en la lista y no
    en el elemento."""
    st = _estructura_dinamica()
    longitud = len(st)
    assert longitud < 5
    st.insert(0, 5)
    assert len(st) == longitud + 1
    assert st[0] == 5


def test_f06_set_admite_una_lista_de_grupos():
    """set() tambien es la via del dict, y ahi nadie la probaba."""
    set_seed(4)
    dom = Domain()
    dom.define_group("g")
    dom.define_integer_in_group("g", "a", 0, 100)
    dom.define_static_structure("v", 2)
    dom.set_structure_to_variable("v", "g")

    st = Solution(dom).get("v")
    st.set([{"a": 11}, {"a": 22}])
    assert [st[i]["a"] for i in range(2)] == [11, 22]


def test_f19_una_estructura_dinamica_alcanza_su_longitud_maxima():
    set_seed(5)
    dom = Domain()
    dom.define_dynamic_structure("d", 2, 5)
    dom.set_structure_to_integer("d", 0, 10)
    longitudes = {len(Solution(dom).get("d")) for _ in range(300)}
    assert longitudes == {2, 3, 4, 5}, sorted(longitudes)


def test_f19_una_estructura_dinamica_admite_min_igual_a_max():
    dom = Domain()
    dom.define_dynamic_structure("d", 3, 3)
    dom.set_structure_to_integer("d", 0, 10)
    assert len(Solution(dom).get("d")) == 3


def test_f19_alterar_una_estructura_vacia_no_revienta():
    """Con longitud minima cero la estructura puede estar vacia, y _alterate
    hacia randint(1, 0)."""
    set_seed(5)
    dom = Domain()
    dom.define_dynamic_structure("d", 0, 4)
    dom.set_structure_to_integer("d", 0, 10)

    st = Solution(dom).get("d")
    st.set([])
    st.mutate()
    assert len(st) >= 0


@pytest.mark.parametrize(
    "definir",
    [
        lambda dom: dom.define_dynamic_structure("d", 9, 2),
        lambda dom: dom.define_dynamic_structure("d", -1, 5),
        lambda dom: dom.define_dynamic_structure("d", 1, 5, 0),
        lambda dom: dom.define_static_structure("s", -3),
        lambda dom: dom.define_static_structure("s", 0),
    ],
    ids=["min>max", "min negativo", "paso cero", "longitud negativa", "longitud cero"],
)
def test_f19_una_longitud_imposible_se_rechaza_al_definirla(definir):
    """Ninguna de las dos definiciones validaba sus longitudes."""
    with pytest.raises(ValueError):
        definir(Domain())


# --------------------------------------------------------------------------
# Metaheuristicas
# --------------------------------------------------------------------------


def _esfera_2d():
    dom = Domain()
    dom.define_real("x", -5.0, 5.0)
    dom.define_real("y", -5.0, 5.0)
    return dom, lambda s: (s["x"] - 1.0) ** 2 + (s["y"] + 2.0) ** 2


def test_f02_tpe_initialize_devuelve_la_mejor_solucion():
    from metagen.metaheuristics import TPE

    set_seed(1)
    dom = Domain()
    dom.define_real("x", -5.0, 5.0)
    tpe = TPE(
        dom,
        lambda s: (s["x"] - 1.0) ** 2,
        max_iterations=1,
        warmup_iterations=0,
        candidate_pool_size=3,
    )
    poblacion, mejor = tpe.initialize(10)
    assert mejor.get_fitness() == min(s.get_fitness() for s in poblacion)


def _dominio_tpe():
    from metagen.metaheuristics.tpe.tpe_tools import TPEConnector

    dominio = Domain(connector=TPEConnector())
    dominio.define_real("r", -5.0, 5.0)
    dominio.define_integer("n", 0, 10)
    dominio.define_categorical("c", ["a", "b", "c"])
    return dominio


def test_f22_el_remuestreo_de_tpe_no_sale_del_dominio():
    """F-22: la rama de reserva hacia `uniform(min_value, max_value + 1)`, con un +1
    que es de `integers()` de numpy, cuyo limite superior es exclusivo. Y el valor se
    asignaba con `self.value = ...`, saltandose `set()` y su `check()`.

    Se fuerza la rama igualando los valores de referencia, que es cuando sigma vale
    cero. En una ejecucion real de TPE sobre un dominio entero se alcanzaba en 141 de
    960 muestreos.
    """
    set_seed(3)
    dominio = _dominio_tpe()
    solucion = Solution(dominio, connector=dominio.get_connector())
    referencias = [Solution(dominio, connector=dominio.get_connector()) for _ in range(3)]

    for nombre in ("r", "n"):
        for referencia in referencias:
            referencia.set(nombre, solucion[nombre])       # sigma = 0
        _, minimo, maximo, _ = solucion.get(nombre).get_definition().get_attributes()

        for _ in range(200):
            valores = [referencia.get(nombre) for referencia in referencias]
            solucion.get(nombre).resample(valores, valores)
            assert minimo <= solucion[nombre] <= maximo, (
                f"{nombre} se ha ido a {solucion[nombre]}, fuera de "
                f"[{minimo}, {maximo}]"
            )


@pytest.mark.parametrize("nombre,tipo", [("r", float), ("n", int), ("c", str)])
def test_f22_el_remuestreo_devuelve_tipos_nativos(nombre, tipo):
    """`TPECategorical` devolvia escalares de numpy en vez de tipos nativos, que es
    lo que acaba viendo la funcion de fitness del usuario."""
    set_seed(3)
    dominio = _dominio_tpe()
    solucion = Solution(dominio, connector=dominio.get_connector())
    referencias = [Solution(dominio, connector=dominio.get_connector()) for _ in range(3)]

    valores = [referencia.get(nombre) for referencia in referencias]
    solucion.get(nombre).resample(valores, valores)

    assert type(solucion[nombre]) is tipo


def test_f22_la_guarda_de_none_no_revienta(monkeypatch):
    """`if np.isnan(value) or value is None` no podia atrapar un None: `np.isnan(None)`
    lanza TypeError antes de llegar a la segunda mitad."""
    import metagen.metaheuristics.tpe.tpe_tools as herramientas

    set_seed(3)
    dominio = _dominio_tpe()
    solucion = Solution(dominio, connector=dominio.get_connector())
    referencias = [Solution(dominio, connector=dominio.get_connector()) for _ in range(3)]

    monkeypatch.setattr(herramientas, "sample_from_values",
                        lambda tipo, mejores, peores: None)

    for nombre in ("r", "n"):
        valores = [referencia.get(nombre) for referencia in referencias]
        solucion.get(nombre).resample(valores, valores)   # no debe lanzar TypeError
        _, minimo, maximo, _ = solucion.get(nombre).get_definition().get_attributes()
        assert minimo <= solucion[nombre] <= maximo


def test_f13_tpe_no_modifica_el_dominio_del_usuario():
    from metagen.metaheuristics import TPE

    dom = Domain()
    dom.define_real("x", -5.0, 5.0)
    conector_original = dom.get_connector()
    TPE(dom, lambda s: s["x"], max_iterations=1, warmup_iterations=0)
    assert dom.get_connector() is conector_original


def test_f03_el_warmup_no_se_descarta():
    from metagen.metaheuristics import RandomSearch

    set_seed(2)
    dom, fitness = _esfera_2d()
    algoritmo = RandomSearch(dom, fitness, population_size=2, max_iterations=1)
    algoritmo.warmup_iterations = 10
    algoritmo._warmup()
    tras_warmup = algoritmo.best_solution.get_fitness()
    algoritmo._initialize()
    assert algoritmo.best_solution.get_fitness() <= tras_warmup, (
        f"el warmup habia encontrado {tras_warmup} y tras _initialize el mejor "
        f"es {algoritmo.best_solution.get_fitness()}"
    )


def test_f04_el_segundo_hijo_hereda_del_segundo_padre():
    """F-04: el hijo 2 salia copia exacta del padre 1, porque las dos ramas del bucle
    leian `variable_value`, que venia de `self`.

    **Reformulado al cerrar `F-33`**, el 8 de septiembre de 2026.
    Comprobaba que alguna variable del hijo 2 valiera *exactamente* lo que vale en la
    madre, que era como el cruce uniforme trasladaba la herencia: copiando. Con BLX el
    valor se sortea dentro del intervalo que abarcan los dos padres, asi que lleva
    informacion de ambos y no coincide con ninguno, y el test daba un falso positivo.
    Lo que se comprueba ahora es la propiedad y no el mecanismo. Verificado
    reintroduciendo el bug: las dos primeras aserciones fallan con el. La tercera no lo
    caza —los valores del padre caen trivialmente dentro del intervalo— y protege otra
    cosa: que el operador nuevo no invente valores fuera de el.
    """
    from metagen.metaheuristics import GAConnector
    from metagen.metaheuristics.genetic.genetic_tools import GASolution, blend_interval

    nombres = ("a", "b", "c", "d")
    dom = Domain(connector=GAConnector())
    for nombre in nombres:
        dom.define_integer(nombre, 0, 1000)
    foto = lambda solucion: {k: solucion[k] for k in nombres}

    set_seed(3)
    padre = GASolution(dom, connector=dom.get_connector())
    madre = GASolution(dom, connector=dom.get_connector())
    set_seed(50)
    otra_madre = GASolution(dom, connector=dom.get_connector())
    assert [k for k in nombres if padre[k] != madre[k]], (
        "los dos padres son identicos; cambia la semilla")

    set_seed(7)
    _, hijo2 = padre.crossover(madre)
    set_seed(7)
    _, hijo2_con_otra = padre.crossover(otra_madre)

    assert foto(hijo2) != foto(padre), (
        f"el hijo 2 es copia exacta del padre 1, que es F-04: {foto(hijo2)}")

    assert foto(hijo2) != foto(hijo2_con_otra), (
        "cruzar con otra madre da el mismo hijo 2, asi que no depende de la madre")

    for nombre in nombres:
        izquierda, derecha = blend_interval(padre[nombre], madre[nombre], 0, 1000)
        assert izquierda <= hijo2[nombre] <= derecha, (
            f"{nombre} vale {hijo2[nombre]} en el hijo 2, fuera del intervalo "
            f"[{izquierda}, {derecha}] que abarcan sus padres "
            f"({padre[nombre]}, {madre[nombre]})"
        )


def test_f20_sa_no_evalua_una_poblacion_entera_al_inicializar(tmp_path):
    from metagen.metaheuristics import SA

    set_seed(6)
    dom = Domain()
    dom.define_real("x", -5.0, 5.0)
    evaluaciones = {"n": 0}

    def fitness(solucion):
        evaluaciones["n"] += 1
        return (solucion["x"] - 1.0) ** 2

    algoritmo = SA(
        dom,
        fitness,
        warmup_iterations=0,
        max_iterations=2,
        neighbor_population_size=1,
        # En la carpeta temporal del test: "logs/test_SA", relativo al directorio de
        # trabajo, dejaba una carpeta nueva en el repositorio en cada ejecucion (AUD-010).
        log_dir=str(tmp_path / "test_SA"),
    )
    algoritmo.run()
    assert evaluaciones["n"] <= 4, (
        f"2 iteraciones con 1 vecino deberian costar ~3 evaluaciones y han "
        f"costado {evaluaciones['n']}"
    )


def test_f25_sa_devuelve_el_mejor_vecino_no_el_ultimo():
    """F-25: `best_neighbor = neighbor` era un alias, no una copia, y el bucle
    seguia mutando ese mismo objeto. Si el mejor vecino resultaba ser el primero,
    `best_fitness` anunciaba su valor mientras `best_neighbor` apuntaba ya al ultimo
    generado, asi que SA devolvia algo que no era lo mejor que habia visto.
    """
    from metagen.metaheuristics import SA

    dominio, fitness = _dominio_y_fitness_de_prueba()

    for semilla in range(10):
        algoritmo = SA(dominio, fitness, max_iterations=15,
                       neighbor_population_size=5, seed=semilla)
        solucion = algoritmo.run()
        assert solucion.get_fitness() == pytest.approx(
            min(algoritmo.best_solution_fitnesses)), (
            f"semilla {semilla}: devuelve {solucion.get_fitness()} y su historial "
            f"llego a {min(algoritmo.best_solution_fitnesses)}"
        )


def test_f25_los_vecinos_salen_de_la_solucion_actual_no_en_cadena():
    """La otra mitad: cada vecino se generaba mutando el vecino anterior, asi que la
    serie se alejaba del punto explorado en vez de recorrer su vecindario. Con
    `alteration_limit=1.0` ningun vecino puede quedar a mas de 1.0 del punto actual.
    """
    from metagen.metaheuristics import SA

    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)

    vistos = []

    def fitness(solucion):
        vistos.append(solucion["x"])
        return abs(solucion["x"])

    algoritmo = SA(dominio, fitness, warmup_iterations=0, max_iterations=1,
                   neighbor_population_size=10, alteration_limit=1.0, seed=5)
    algoritmo.run()

    partida, vecinos = vistos[0], vistos[1:]
    fuera = [v for v in vecinos if abs(v - partida) > 1.0 + 1e-9]
    assert not fuera, (
        f"{len(fuera)} de {len(vecinos)} vecinos se salen del vecindario de "
        f"{partida:.4f}: {[round(v, 4) for v in fuera]}"
    )


@pytest.mark.parametrize("valor,esperado", [
    (1.5, True),
    (1, True),                      # un entero es un real perfectamente valido
    (3, True),
    (True, False),                  # bool es subclase de int, pero no es un numero aqui
    ("1.5", False),
    (None, False),
], ids=["float", "int", "otro int", "bool", "cadena", "None"])
def test_a08_una_definicion_real_acepta_enteros_y_rechaza_booleanos(valor, esperado):
    """A-08: `RealDefinition` exigia `isinstance(value, float)`, y `isinstance(1, float)`
    es False, asi que rechazaba 1 y cualquier float de numpy."""
    from metagen.framework.domain import RealDefinition

    assert RealDefinition(0.0, 10.0).check_value(valor) is esperado


@pytest.mark.parametrize("valor,esperado", [
    (3, True),
    (True, False),                  # el fallo que cita el hallazgo
    (3.0, False),                   # un real no es un entero
    ("3", False),
], ids=["int", "bool", "float", "cadena"])
def test_a08_una_definicion_entera_rechaza_booleanos(valor, esperado):
    from metagen.framework.domain import IntegerDefinition

    assert IntegerDefinition(0, 10).check_value(valor) is esperado


def test_a08_los_escalares_de_numpy_valen_y_se_normalizan():
    """La otra mitad: `np.float32` se rechazaba, y lo que quedaba guardado era el valor
    tal cual llegara. Ahora se acepta y lo que el usuario lee es un tipo nativo."""
    numpy = pytest.importorskip("numpy")

    dominio = Domain()
    dominio.define_real("x", 0.0, 10.0)
    dominio.define_integer("n", 0, 10)
    solucion = Solution(dominio)

    solucion.set("x", numpy.float32(1.5))
    assert type(solucion["x"]) is float and solucion["x"] == pytest.approx(1.5)

    solucion.set("n", numpy.int64(3))
    assert type(solucion["n"]) is int and solucion["n"] == 3

    # Y un entero en una variable real se guarda como real, no como entero.
    solucion.set("x", 1)
    assert type(solucion["x"]) is float and solucion["x"] == 1.0


def test_a08_un_booleano_se_rechaza_por_ser_booleano():
    """Antes tambien fallaba, pero por accidente y en otro sitio: el conector decia
    «The class True has not been registered», que no explica nada."""
    dominio = Domain()
    dominio.define_integer("n", 0, 10)

    with pytest.raises(Exception) as fallo:
        Solution(dominio).set("n", True)
    assert "registered" not in str(fallo.value)


def test_a10_la_clase_base_no_pierde_el_mejor_aunque_la_subclase_se_olvide():
    """A-10: `_iterate` hacia `self.best_solution = best_individual` sin comparar, asi
    que el elitismo dependia de que cada subclase se acordara.

    Hoy ninguna se olvida —medido: los siete algoritmos dan el mismo resultado antes y
    despues— asi que lo que se prueba es la proteccion, con una subclase que devuelve
    a proposito algo peor de lo que ya habia encontrado.
    """
    from metagen.metaheuristics.base import Metaheuristic

    dominio, fitness = _dominio_y_fitness_de_prueba()

    class Olvidadiza(Metaheuristic):
        def initialize(self, num_solutions=10):
            buena = Solution(dominio)
            buena.set_fitness(1.0)
            return [buena], buena

        def iterate(self, solutions):
            mala = Solution(dominio)
            mala.set_fitness(99.0)          # peor que la inicial, a proposito
            return [mala], mala

        def stopping_criterion(self) -> bool:
            return self.current_iteration >= 3

    algoritmo = Olvidadiza(dominio, fitness, warmup_iterations=0)
    mejor = algoritmo.run()

    assert mejor.get_fitness() == 1.0, (
        f"la clase base ha dejado que la subclase perdiera el mejor: {mejor.get_fitness()}"
    )
    assert algoritmo.best_solution_fitnesses == [1.0, 1.0, 1.0]


def test_a10_una_subclase_sin_criterio_de_parada_no_se_puede_instanciar():
    """La otra mitad: `stopping_criterion` devolvia False por defecto, asi que una
    subclase que se olvidara de implementarlo entraba en un bucle infinito sin decir
    por que. Ahora es abstracto y falla al construirse."""
    from metagen.metaheuristics.base import Metaheuristic

    dominio, fitness = _dominio_y_fitness_de_prueba()

    class SinParada(Metaheuristic):
        def initialize(self, num_solutions=10):
            s = Solution(dominio)
            return [s], s

        def iterate(self, solutions):
            return solutions, solutions[0]

    with pytest.raises(TypeError) as fallo:
        SinParada(dominio, fitness)
    assert "stopping_criterion" in str(fallo.value)


@pytest.mark.parametrize("nombre", ["GA", "SSGA", "Memetic"])
def test_a07_los_geneticos_explican_que_necesitan_el_conector(nombre):
    """A-07: con un `Domain()` normal los tres morian en la primera iteracion con
    `AttributeError: 'Solution' object has no attribute 'crossover'`, que no dice que
    hacer. Ahora fallan al construirse y con instrucciones."""
    import metagen.metaheuristics as paquete

    clase = getattr(paquete, nombre)
    dominio, fitness = _dominio_y_fitness_de_prueba()

    with pytest.raises(ValueError) as fallo:
        clase(dominio, fitness, population_size=4, max_iterations=2, seed=1)

    mensaje = str(fallo.value)
    assert "crossover" in mensaje
    assert "GAConnector" in mensaje


@pytest.mark.parametrize("nombre", ["GA", "SSGA", "Memetic"])
def test_a07_un_conector_propio_con_crossover_vale(nombre):
    """La comprobacion pregunta por la capacidad, no por la clase `GAConnector`: quien
    traiga su propio conector con su propio operador de cruce tiene que seguir
    pudiendo. El conector es el mecanismo de extension del framework."""
    import metagen.metaheuristics as paquete
    from metagen.framework import BaseConnector
    from metagen.framework.domain import (BaseDefinition, CategoricalDefinition,
                                          IntegerDefinition, RealDefinition,
                                          StaticStructureDefinition)
    from metagen.metaheuristics.genetic.genetic_tools import GASolution, GAStructure
    import metagen.framework.solution as tipos

    class CruceMio(GASolution):
        pass

    class ConectorMio(BaseConnector):
        def __init__(self):
            super().__init__()
            self.register(BaseDefinition, CruceMio, dict)
            self.register(IntegerDefinition, tipos.Integer, int)
            self.register(RealDefinition, tipos.Real, float)
            self.register(CategoricalDefinition, tipos.Categorical, str)
            self.register(StaticStructureDefinition, (GAStructure, "static"), list)

    clase = getattr(paquete, nombre)
    dominio = Domain(connector=ConectorMio())
    dominio.define_real("x", -5.0, 5.0)

    clase(dominio, lambda s: s["x"] ** 2, population_size=4, max_iterations=2, seed=1)


def test_a05_la_sustitucion_del_ssga_mete_a_los_dos_mejores():
    """A-05 quedo **refutado**: la version por valor daba el mismo resultado, porque
    `index()` rescanea la lista tras la primera sustitucion y encuentra al otro
    duplicado. Comprobado con 4096 casos exhaustivos y 200000 aleatorios.

    Este test **no distingue las dos versiones** —pasa con las dos— y esta aqui a
    proposito: fija la propiedad que el bloque debe cumplir, para que un refactor
    futuro que la rompa se vea. Es lo que motivo pasar a trabajar por indices.
    """
    import heapq

    from metagen.metaheuristics import GAConnector

    set_seed(1)
    dominio = Domain(connector=GAConnector())
    dominio.define_integer("n", 0, 9)
    tipo = dominio.get_connector().get_type(dominio.get_core())

    def individuo(valor, fitness):
        s = tipo(dominio, connector=dominio.get_connector())
        s.set("n", valor)
        s.set_fitness(fitness)
        return s

    # Los dos peores son iguales, y los dos hijos los mejoran.
    poblacion = [individuo(1, 1.0), individuo(9, 9.0), individuo(9, 9.0), individuo(2, 2.0)]
    hijos = [individuo(0, 0.1), individuo(3, 0.2)]

    peores = heapq.nlargest(2, range(len(poblacion)),
                            key=lambda i: poblacion[i].get_fitness())
    candidatos = [poblacion[i] for i in peores] + hijos
    mejores = heapq.nsmallest(2, candidatos, key=lambda s: s.get_fitness())
    for indice, reemplazo in zip(peores, mejores):
        poblacion[indice] = reemplazo

    valores = sorted(s["n"] for s in poblacion)
    assert valores == [0, 1, 2, 3], (
        f"los dos hijos deberian haber entrado y los dos peores salido; queda {valores}"
    )


def test_a04_random_search_descarta_el_peor_no_el_ultimo(monkeypatch):
    """A-04: `solutions[:-1]` descartaba el individuo de la ultima posicion, que no
    tiene por que ser el peor; la docstring dice que se preserva el mejor. Medido, la
    poblacion `[3.10, 12.19, 2.28, 18.28, 0.13]` perdia el 0.13 —el mejor— y conservaba
    el 18.28.

    Se anula `mutate` para que los fitness no cambien y se pueda ver quien sobrevive.
    """
    from metagen.metaheuristics import RandomSearch

    dominio, fitness = _dominio_y_fitness_de_prueba()
    algoritmo = RandomSearch(dominio, fitness, population_size=5, max_iterations=1,
                             seed=7)
    algoritmo.pre_execution()
    algoritmo._warmup()
    algoritmo._initialize()

    poblacion = list(algoritmo.current_solutions)
    valores = [s.get_fitness() for s in poblacion]
    peor = max(valores)

    monkeypatch.setattr(Solution, "mutate", lambda self, *a, **k: None)
    nuevas, _ = algoritmo.iterate(poblacion)

    assert len(nuevas) == len(poblacion)
    # El primero es la copia elite; los demas son la poblacion menos el peor.
    supervivientes = sorted(s.get_fitness() for s in nuevas[1:])
    esperado = sorted(v for v in valores if v != peor)
    assert supervivientes == esperado, (
        f"deberia haber descartado el peor ({peor}); poblacion {sorted(valores)}, "
        f"supervivientes {supervivientes}"
    )


def test_f20_la_temperatura_no_baja_de_t_min():
    """La otra mitad: `self.T_min = 1e-8` estaba asignado y no se leia en ningun
    sitio, asi que el enfriamiento tendia a cero y el criterio de Metropolis dejaba
    de aceptar empeoramientos sin que nadie lo dijera."""
    from metagen.metaheuristics import SA

    dominio, fitness = _dominio_y_fitness_de_prueba()
    algoritmo = SA(dominio, fitness, max_iterations=300, initial_temp=1.0,
                   cooling_rate=0.5, seed=1)
    algoritmo.run()

    assert algoritmo.current_temp == algoritmo.T_min


def test_f21_run_no_apaga_un_ray_que_no_arranco():
    """F-21: run() llamaba a ray.shutdown() siempre que Ray estuviera arrancado,
    lo hubiera arrancado el o no.

    Se salta sin Ray instalado, que es el caso del CI.
    """
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics import RandomSearch

    dominio, fitness = _dominio_y_fitness_de_prueba()

    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=1, include_dashboard=False, ignore_reinit_error=True)
    try:
        RandomSearch(
            dominio, fitness, population_size=2, max_iterations=1,
            distributed=True, seed=7,
        ).run()
        assert ray.is_initialized(), (
            "run() ha apagado un runtime de Ray que no habia arrancado el"
        )
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


_GUION_F24 = """
import sys


class BloqueaRay:
    '''Hace que cualquier `import ray` falle, haya Ray instalado o no.'''

    @staticmethod
    def find_spec(nombre, ruta=None, destino=None):
        if nombre == "ray" or nombre.startswith("ray."):
            raise ModuleNotFoundError("No module named 'ray'", name="ray")
        return None


sys.meta_path.insert(0, BloqueaRay)

from metagen.framework import Domain, Solution
from metagen.metaheuristics import Memetic, GAConnector

dominio = Domain(connector=GAConnector())
dominio.define_real("x", -5.0, 5.0)
dominio.define_real("y", -5.0, 5.0)

memetico = Memetic(
    dominio, lambda s: s["x"] ** 2 + s["y"] ** 2,
    population_size=10, max_iterations=3, neighbor_population_size=3, seed=3,
)
memetico.run()
print("ok")
"""


def test_f11_la_busqueda_local_distribuida_reparte_la_poblacion():
    """F-11: `population[:count]` sin avanzar el cursor, asi que todos los workers
    recibian la misma porcion inicial. Con 9 individuos repartidos en 3, solo se
    buscaba sobre los 3 primeros y la poblacion volvia siendo tres copias de ellos.

    Necesita Ray de verdad, asi que se salta en el CI.
    """
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics.memetic.memetic_distributed_tools import \
        distributed_population_local_search

    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=3, include_dashboard=False, ignore_reinit_error=True)
    try:
        set_seed(1)
        dominio = Domain()
        dominio.define_integer("id", 0, 100)

        # Identidades distinguibles, para saber quien vuelve.
        poblacion = []
        for i in range(9):
            individuo = Solution(dominio)
            individuo.set("id", i * 10)
            individuo.set_fitness(float(i))
            poblacion.append(individuo)

        entrada = {individuo["id"] for individuo in poblacion}

        # Sin vecinos ni alteracion, la busqueda local devuelve lo que recibe: lo
        # unico que se mide aqui es el reparto.
        salida = distributed_population_local_search(
            poblacion, lambda s: float(s["id"]), neighbor_population_size=0,
            alteration_limit=0.0, distribution_level=1)

        assert {individuo["id"] for individuo in salida} == entrada, (
            "la busqueda local distribuida ha perdido individuos por el camino"
        )
        assert len(salida) == len(poblacion)
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


def test_f24_el_memetico_no_necesita_ray():
    """F-24: mm_tools importaba ray a nivel de modulo, asi que `Memetic` no existia
    en una instalacion sin el extra distribuido, pese a que el README lo anuncia.

    Se bloquea `ray` en un subproceso en vez de saltar el test cuando esta
    instalado: asi la comprobacion corre en cualquier maquina, y no solo en un
    entorno sin extras como hacia antes.
    """
    resultado = subprocess.run(
        [sys.executable, "-c", _GUION_F24],
        capture_output=True,
        text=True,
    )
    assert resultado.returncode == 0, (
        "el memetico no se puede importar ni ejecutar sin Ray:\n"
        f"{resultado.stdout}{resultado.stderr}"
    )
    assert resultado.stdout.strip().endswith("ok")


def _raiz_del_repo() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[2]


def _pyproject() -> dict:
    """`pyproject.toml` leido del arbol, que es donde vive la metadata desde la 1.0.0
    (antes, en `setup.cfg`). `tomllib` existe desde Python 3.11; en 3.10 lo trae pip."""
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        from pip._vendor import tomli as tomllib
    return tomllib.loads((_raiz_del_repo() / "pyproject.toml").read_text())


def test_p01_la_licencia_declarada_es_la_del_fichero_license():
    """P-01: `setup.cfg` clasificaba el paquete como MIT frente a un `LICENSE` GPL-3.0
    y 40 cabeceras GPLv3 en `src/`. PyPI anunciaba MIT desde la 0.2.0."""
    raiz = _raiz_del_repo()
    proyecto = _pyproject()["project"]
    licencia = (raiz / "LICENSE").read_text()

    assert "GNU GENERAL PUBLIC LICENSE" in licencia
    assert "MIT" not in (raiz / "pyproject.toml").read_text()
    # Una expresion SPDX: con ella el clasificador de licencia sobra, y setuptools lo rechaza.
    assert proyecto["license"] == "GPL-3.0-or-later"
    assert not any(c.startswith("License ::") for c in proyecto["classifiers"])
    assert proyecto["license-files"] == ["LICENSE"]



def _extra_test_de_setup_cfg() -> list[str]:
    """Los requisitos del extra `test` tal y como los declara `pyproject.toml` (el nombre
    viene de cuando vivian en `setup.cfg`). Se lee el fichero y no la metadata instalada:
    esta refleja la ultima `pip install -e .`, no lo que hay en el arbol, y con ella el
    test aprobaba una declaracion antigua."""
    return list(_pyproject()["project"]["optional-dependencies"]["test"])

def test_p08_los_extras_declaran_un_requisito_por_linea():
    """P-08: los extras se separaban con ";", que PEP 508 lee como el comienzo de un
    marcador de entorno. En un `.cfg` setuptools parte por ahi y funciona de milagro,
    pero el mismo texto en un `pyproject.toml` perderia en silencio todo lo que vaya
    detras del primer requisito.

    Y comprueba lo que el diagnostico no listaba: que lo que la suite necesita y no
    es dependencia del paquete lo declare el extra `test`. Fue `pytest-csv-params`
    hasta que los tests dirigidos por CSV se reescribieron en linea; hoy es
    `scikit-learn`, que el problema de hiperparametros del banco necesita (P-05).
    """
    extras = _pyproject()["project"]["optional-dependencies"]
    requisitos = [r for lista in extras.values() for r in lista]
    assert requisitos, "no se han encontrado requisitos en los extras"
    # En `pyproject.toml` es donde el ";" haria dano de verdad: cada requisito es un
    # elemento de la lista, y ninguno lleva dos pegados.
    for requisito in requisitos:
        assert ";" not in requisito, f"el extra sigue usando ';': {requisito!r}"
    # Y los de las herramientas, que no son del paquete: la documentacion y los chequeos del CI.
    assert set(extras) == {"tensorboard", "distributed", "netcdf", "report", "test", "all", "docs", "dev"}
    assert set(extras["all"]) == (set(extras["tensorboard"]) | set(extras["distributed"]) | set(extras["netcdf"])
                                  | set(extras["report"]))

    assert any("scikit-learn" in r for r in _extra_test_de_setup_cfg()), (
        "scikit-learn, que el banco necesita, no lo declara el extra `test`"
    )


def test_p02_la_version_minima_de_python_dice_lo_mismo_en_los_tres_sitios():
    """P-02: el badge del README decia >=3.12, el texto 3.10+ y `python_requires`
    >=3.10. El minimo real es 3.10, por `itertools.pairwise`."""
    raiz = _raiz_del_repo()
    readme = (raiz / "README.md").read_text()

    assert "python->=3.10" in readme
    assert "Python 3.10+" in readme
    assert _pyproject()["project"]["requires-python"] == ">=3.10"


def test_p03_nada_apunta_al_repositorio_antiguo():
    """P-03: badges, enlaces de Colab y las URLs de `setup.cfg` apuntaban a
    `DataLabUPO/MetaGen`; el repositorio vive en
    `Data-Science-Big-Data-Research-Lab/MetaGen`."""
    raiz = _raiz_del_repo()
    ficheros = [raiz / "README.md", raiz / "pyproject.toml"]
    ficheros += list((raiz / "docs").rglob("*.rst"))

    culpables = [str(f.relative_to(raiz)) for f in ficheros
                 if "DataLabUPO/MetaGen" in f.read_text()]
    assert not culpables, f"siguen apuntando al repositorio antiguo: {culpables}"


def test_p07_los_csv_de_parametros_no_estan_ignorados():
    """P-07: `.gitignore` excluia `*.csv`, y los parametros de los tests son CSV, asi
    que cualquiera nuevo se quedaba fuera del commit sin que `git status` lo dijera."""
    raiz = _raiz_del_repo()
    # test_parameters/ went away when the CSV-driven tests were inlined; the rule
    # now covers any CSV under test/, which is what the finding was about.
    candidato = "test/framework/nuevo_ejemplo.csv"
    # Outside a git work tree, such as a copy made with git archive or an unpacked sdist,
    # .gitignore has no effect and git cannot answer (it exits with 128): nothing to check.
    try:
        en_un_repo = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=raiz,
                                    capture_output=True, text=True).returncode == 0
    except FileNotFoundError:
        en_un_repo = False
    if not en_un_repo:
        pytest.skip("needs a git work tree")

    resultado = subprocess.run(
        ["git", "check-ignore", "-q", candidato],
        cwd=raiz, capture_output=True, text=True,
    )
    # check-ignore devuelve 0 si el fichero esta ignorado, 1 si no.
    assert resultado.returncode == 1, (
        f"{candidato} sigue ignorado por .gitignore"
    )


def test_p09_el_paquete_lleva_el_marcador_py_typed():
    """P-09: sin el marcador de PEP 561, mypy trata `metagen` como `Any` desde fuera
    del paquete, pese a estar anotado de arriba abajo."""
    raiz = _raiz_del_repo()

    assert (raiz / "src" / "metagen" / "py.typed").is_file()
    # Y tiene que viajar en el paquete construido, no solo estar en el arbol.
    assert _pyproject()["tool"]["setuptools"]["package-data"]["metagen"] == ["py.typed"]


def test_p04_la_suite_completa_se_recolecta_sin_los_extras_opcionales():
    """P-04: ``pytest test`` abortaba en la recoleccion porque el antiguo
    ``unit_test.py`` importaba ``ray`` y, de forma transitiva via el dispatcher,
    ``tensorflow``. Ese modulo se retiro al reorganizar los tests; lo que se protege
    es la garantia: sin los extras opcionales, la recoleccion de toda la suite no
    debe abortar nunca, venga de donde venga la importacion.
    """
    ray_presente = importlib.util.find_spec("ray") is not None
    tf_presente = importlib.util.find_spec("tensorflow") is not None
    if ray_presente and tf_presente:
        pytest.skip(
            "ray y tensorflow instalados: sin ningun extra ausente el fallo de "
            "recoleccion no se observa"
        )
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    resultado = subprocess.run(
        # Sin cache: el pytest hijo corre en el repositorio y escribia .pytest_cache en el (AUD-010).
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "test"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    assert resultado.returncode == 0, (
        "la recoleccion de `pytest test` aborto sin los extras opcionales "
        f"(exit {resultado.returncode}):\n{resultado.stdout}{resultado.stderr}"
    )


_GUION_A11 = """
import logging

# Un logger que no es de MetaGen, creado antes de importar nada.
ajeno = logging.getLogger("la_aplicacion")
assert not hasattr(ajeno, "detailed_info"), "el logger ajeno ya traia detailed_info"

import metagen.logging.metagen_logger as m

# 1. El parcheo de logging.Logger repartia detailed_info a todo el proceso.
assert not hasattr(ajeno, "detailed_info"), "importar MetaGen ha parcheado logging.Logger"
assert not hasattr(logging.getLogger("otra_app"), "detailed_info")
assert hasattr(m.metagen_logger, "detailed_info"), "el logger de MetaGen lo ha perdido"

# 2. Al importar, una libreria solo debe instalar un NullHandler.
tipos = [type(h).__name__ for h in m.metagen_logger.handlers]
assert tipos == ["NullHandler"], tipos

# 3. get_remote_metagen_logger anadia un handler nuevo en cada llamada.
remoto = m.get_remote_metagen_logger()
for _ in range(19):
    m.get_remote_metagen_logger()
assert len(remoto.handlers) == 1, len(remoto.handlers)

# 4. set_metagen_logger_level hacia None.close() sin handler de consola, y dos
#    llamadas seguidas deben dejar uno solo.
m.set_metagen_logger_level(logging.INFO)
m.set_metagen_logger_level(m.DETAILED_INFO)
consolas = [h for h in m.metagen_logger.handlers if h.get_name() == "console"]
assert len(consolas) == 1, len(consolas)
assert m.metagen_logger.level == m.DETAILED_INFO

print("ok")
"""


def test_a11_el_logger_no_toca_el_logging_del_proceso():
    """A-11: el modulo parcheaba `logging.Logger`, instalaba un StreamHandler al
    importarse, acumulaba un handler por llamada a `get_remote_metagen_logger` y
    reventaba en `set_metagen_logger_level` si no habia handler de consola.

    Va en un subproceso porque las tres primeras se deciden en el momento de
    importar, y dentro de pytest el modulo ya esta importado.
    """
    resultado = subprocess.run(
        [sys.executable, "-c", _GUION_A11],
        capture_output=True,
        text=True,
    )
    assert resultado.returncode == 0, f"{resultado.stdout}{resultado.stderr}"
    assert resultado.stdout.strip().endswith("ok")


def test_a12_tensorboard_esta_apagado_por_defecto(tmp_path, monkeypatch):
    """A-12: TensorBoard se activaba por el mero hecho de estar instalado, sin
    forma de apagarlo, asi que un barrido de cientos de configuraciones dejaba
    cientos de directorios en `logs/`."""
    from metagen.metaheuristics import RandomSearch

    dominio, fitness = _dominio_y_fitness_de_prueba()

    monkeypatch.chdir(tmp_path)
    for semilla in range(5):
        algoritmo = RandomSearch(dominio, fitness, population_size=3,
                                 max_iterations=2, seed=semilla)
        assert algoritmo.logger is None
        algoritmo.run()

    escrito = list(tmp_path.iterdir())
    assert escrito == [], f"cinco ejecuciones por defecto han escrito {escrito}"


def test_a12_tensorboard_se_enciende_al_pedirlo(tmp_path, monkeypatch):
    """El apagado no puede llevarse por delante la funcionalidad: con `log_dir`
    explicito TensorBoard sigue registrando."""
    pytest.importorskip("tensorboard")
    from metagen.metaheuristics import RandomSearch

    dominio, fitness = _dominio_y_fitness_de_prueba()

    monkeypatch.chdir(tmp_path)
    algoritmo = RandomSearch(dominio, fitness, population_size=3, max_iterations=2,
                             seed=0, log_dir="mis_curvas")
    assert algoritmo.logger is not None
    algoritmo.run()

    assert (tmp_path / "mis_curvas").is_dir()


# --------------------------------------------------------------------------
# CVOA
# --------------------------------------------------------------------------


def test_f08_aislar_un_individuo_no_bloquea_la_hebra():
    """F-08: isolate_individual_conditional_state tomaba self.lock y dentro llamaba a
    get_individual_state, que lo volvia a tomar. Un threading.Lock no es
    reentrante, asi que la hebra se bloqueaba contra si misma. Desde F-45 ese metodo
    es `isolate`, y ya no anida nada por si mismo, asi que el test reproduce el
    anidamiento: toma el cerrojo y, con el tomado, llama a un metodo que lo toma.

    Se ejecuta en una hebra demonio con espera limitada: si el fallo vuelve, el
    test falla en vez de colgar la suite entera.
    """
    from metagen.metaheuristics.cvoa.local_state import LocalPandemicState

    dominio, _ = _dominio_y_fitness_de_prueba()
    estado = LocalPandemicState(Solution(dominio))
    individuo = Solution(dominio)

    def aislar_con_el_cerrojo_tomado():
        with estado.lock:
            estado.isolate(individuo)

    hilo = threading.Thread(target=aislar_con_el_cerrojo_tomado, daemon=True)
    hilo.start()
    hilo.join(timeout=10)

    assert not hilo.is_alive(), "isolate se ha quedado bloqueada sobre su propio cerrojo"
    # Y ademas hace su trabajo: el individuo queda contado como aislado.
    assert individuo in estado.isolated


# F-09 y F-10 protegian `insert_into_set_strain` y sus dos fronteras, `worst_superspreader`
# y `best_dead`. F-48 retiro ese mecanismo: elegia al reves, muriendo el mejor y contagiando
# mas el peor, heredado de la rama `sets` del Java original, y sus tres tests se retiran con
# el (`test_f09_insertar_en_el_conjunto_de_muertos_no_revienta`,
# `test_f10_el_peor_superspreader_arranca_siendo_el_mejor` y
# `test_f10_el_reemplazo_del_peor_superspreader_se_ejecuta`). Lo correcto lo fija F-48.


# --------------------------------------------------------------------------------
# F-49 · Integer.mutate resortea el valor y puede dejarlo igual: sobre un bit, la mitad de las veces
# --------------------------------------------------------------------------------

def test_f49_mutar_un_entero_siempre_lo_cambia():
    """F-49: `Integer.mutate` sorteaba un valor nuevo sobre la ventana entera, valor
    actual incluido, asi que sobre un dominio de dos valores no cambiaba nada la mitad
    de las veces; `Categorical.mutate` ya excluia el actual. Un bit mutado es siempre el
    bit contrario, y un entero con paso cambia y se queda en su rejilla."""
    from metagen.framework.solution.types.integer import Integer
    from metagen.framework.domain import IntegerDefinition

    set_seed(3)
    bit = Integer(IntegerDefinition(0, 1))
    for _ in range(200):
        antes = bit.get()
        bit.mutate()
        assert bit.get() == 1 - antes

    con_paso = Integer(IntegerDefinition(10, 50, 5))
    for _ in range(200):
        antes = con_paso.get()
        con_paso.mutate(alteration_limit=7)
        assert con_paso.get() != antes
        assert 10 <= con_paso.get() <= 50 and (con_paso.get() - 10) % 5 == 0
        assert abs(con_paso.get() - antes) <= 7


def test_f49_un_entero_con_una_ventana_estrecha_no_revienta_y_se_mueve_un_paso():
    """Una ventana mas estrecha que el paso no revienta al mutar. Hasta F-50 se quedaba
    como estaba, porque solo contenia el valor actual; desde F-50 el vecindario tiene al
    menos un paso de rejilla y el entero se mueve exactamente uno. Un dominio de un solo
    punto de rejilla, el unico caso sin nada a lo que mutar, no se puede declarar: las
    precondiciones exigen al menos tres."""
    from metagen.framework.solution.types.integer import Integer
    from metagen.framework.domain import IntegerDefinition

    set_seed(3)
    vistos = set()
    entero = Integer(IntegerDefinition(0, 100, 10))
    for _ in range(100):
        entero.set(50)
        entero.mutate(alteration_limit=3)
        vistos.add(entero.get())
    assert vistos == {40, 60}


# --------------------------------------------------------------------------------
# F-50 · La ventana de mutacion de un entero se trunca: sesgada hacia abajo y atascada
# --------------------------------------------------------------------------------

def test_f50_la_ventana_de_mutacion_de_un_entero_es_simetrica_y_se_mueve():
    """F-50: la ventana `[v - L, v + L]` se pasaba a enteros con `int()`, que trunca
    hacia cero: el extremo inferior llegaba un entero de mas y el superior uno de menos,
    y con un limite menor que un paso el valor no se movia. Con `RelativeAlteration(0.2)`
    un bit a 0 no volteaba nunca y un entero en [0, 4] desde 2 solo podia bajar. Ahora el
    vecindario es simetrico y de al menos un paso de rejilla."""
    from metagen.framework import RelativeAlteration
    from metagen.framework.solution.types.integer import Integer
    from metagen.framework.domain import IntegerDefinition

    set_seed(5)
    for dominio, inicio, esperados in [((0, 1), 0, {1}), ((0, 1), 1, {0}),
                                       ((0, 4), 2, {1, 3}), ((0, 4), 0, {1}),
                                       ((0, 9), 4, {3, 5}), ((-5, 5), -5, {-4, -3})]:
        vistos = set()
        entero = Integer(IntegerDefinition(*dominio))
        for _ in range(300):
            entero.set(inicio)
            entero.mutate(alteration_limit=RelativeAlteration(0.2))
            vistos.add(entero.get())
        assert vistos == esperados, (dominio, inicio, vistos)


# --------------------------------------------------------------------------------
# F-51 · Pedir el logger de MetaGen por su nombre antes de importar el paquete deja a CVOA sin detailed_info
# --------------------------------------------------------------------------------

_GUION_F51 = """
import logging
logging.getLogger("metagen_logger")          # pedido por su nombre antes que MetaGen
from metagen.framework import Domain
from metagen.metaheuristics import StrainProperties, cvoa_launcher
from metagen.logging.metagen_logger import metagen_logger
domain = Domain()
domain.define_real("x", -1.0, 1.0)
cepas = [StrainProperties("S1", pandemic_duration=3, social_distancing=1)]
cvoa_launcher(cepas, domain, lambda s: s["x"] ** 2, seed=0)
metagen_logger.detailed_info("ok")
print(type(metagen_logger).__name__)
"""


def test_f51_el_logger_de_metagen_funciona_aunque_se_pida_antes_por_su_nombre():
    """F-51: MetaGen construye su logger cambiando la clase de logger solo durante la
    llamada; si alguien lo habia pedido antes por el nombre, logging devolvia el que ya
    existia, un Logger normal sin detailed_info, y CVOA reventaba al informar."""
    resultado = subprocess.run([sys.executable, "-c", _GUION_F51], capture_output=True, text=True)
    assert resultado.returncode == 0, resultado.stderr[-800:]
    assert resultado.stdout.strip().endswith("MetaGenLogger")


# --------------------------------------------------------------------------------
# F-52 · Una carpeta con el nombre de un extra opcional se toma por el paquete instalado
# --------------------------------------------------------------------------------

def test_f52_una_carpeta_con_el_nombre_de_un_extra_no_cuenta_como_instalado(tmp_path, monkeypatch):
    """F-52: ``is_package_installed`` preguntaba a ``find_spec``, que da por bueno un
    directorio sin ``__init__.py`` como paquete de espacio de nombres. Una carpeta ``ray``
    en el directorio actual -la que deja el propio Ray en ``/tmp``- hacia creer que Ray
    estaba instalado, y ``import metagen.metaheuristics`` reventaba con
    ``module 'ray' has no attribute 'remote'``. Un paquete de verdad si cuenta."""
    from metagen.metaheuristics.import_helper import is_package_installed

    (tmp_path / "metagen_extra_de_prueba").mkdir()
    monkeypatch.syspath_prepend(str(tmp_path))
    assert not is_package_installed("metagen_extra_de_prueba")

    (tmp_path / "metagen_extra_de_prueba" / "__init__.py").write_text("")
    import importlib
    importlib.invalidate_caches()
    assert is_package_installed("metagen_extra_de_prueba")


def test_f52_metagen_importa_desde_una_carpeta_con_un_directorio_ray(tmp_path):
    """El caso de verdad, donde Ray no esta instalado: importar desde un directorio que
    contiene una carpeta ``ray``."""
    import importlib.util
    if importlib.util.find_spec("ray") is not None and importlib.util.find_spec("ray").origin:
        pytest.skip("Ray esta instalado: el paquete de verdad tapa la carpeta")
    (tmp_path / "ray").mkdir()
    resultado = subprocess.run([sys.executable, "-c", "import metagen.metaheuristics"],
                               cwd=tmp_path, capture_output=True, text=True)
    assert resultado.returncode == 0, resultado.stderr[-600:]


# --------------------------------------------------------------------------------
# F-48 · Los conjuntos acotados de CVOA eligen al reves: muere el mejor y contagia mas el peor
# --------------------------------------------------------------------------------

def _cepa_con_portadores(fitness_values, **propiedades):
    """Una cepa con tantos portadores como valores, en ese orden de llegada, cada uno
    con el fitness dado a mano."""
    from metagen.metaheuristics.cvoa.cvoa import CVOA
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties
    from metagen.metaheuristics.cvoa.local_state import LocalPandemicState

    set_seed(1)
    dominio, fitness = _dominio_y_fitness_de_prueba()
    cepa = CVOA(LocalPandemicState(Solution(dominio)), dominio, fitness, StrainProperties("S1", **propiedades))
    portadores = []
    for valor in fitness_values:
        portador = Solution(dominio)
        portador.set_fitness(valor)
        cepa.infected.add(portador)
        portadores.append(portador)
    cepa.best_strain_solution = portadores[0]
    return cepa, portadores


def test_f48_mueren_los_peores_y_contagian_mas_los_mejores():
    """F-48: la rama `sets` del Java original sustituyo la ordenacion por fitness por
    conjuntos acotados que se llenaban por orden de llegada y, llenos, reemplazaban al
    reves: el conjunto de muertos se quedaba con el mejor y el de supercontagiadores con
    el peor. MetaGen lo heredo. Con seis portadores que llegan de mejor a peor, p_die 0.5
    y p_superspreader 1/3, tienen que morir los tres peores y ser supercontagiadores los
    dos mejores; con el codigo anterior morian los tres primeros en llegar, que eran los
    mejores."""
    cepa, portadores = _cepa_con_portadores([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], p_die=0.5, p_superspreader=1 / 3)

    cepa.update_pandemic_global_state()

    assert set(cepa.dead) == set(portadores[3:]), "tienen que morir los tres peores"
    assert set(cepa.superspreaders) == set(portadores[:2]), "los supercontagiadores son los dos mejores"
    informe = cepa.global_state.get_pandemic_report()
    assert informe["deaths"] == 3 and informe["recovered"] == 3


def test_f48_un_portador_solo_no_muere():
    """Como en las dos versiones Java: con un unico infectado, el paciente cero, ceil(p_die)
    daba 1 y lo mataba en la primera iteracion. Un portador solo contagia y no muere."""
    cepa, portadores = _cepa_con_portadores([7.0])

    cepa.update_pandemic_global_state()

    assert len(cepa.dead) == 0
    assert set(cepa.superspreaders) == {portadores[0]}


def test_f23_una_cepa_no_muere_al_encontrar_la_primera_mejora():
    """F-23: `third_condition = best_strain_solution_found and self.time > 1`, con
    una bandera que nadie reiniciaba, mataba la cepa en la iteracion siguiente a su
    primera mejora: se paraba justamente porque estaba funcionando.
    """
    from metagen.metaheuristics import cvoa_launcher
    from metagen.metaheuristics.cvoa import cvoa as cvoa_local
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties

    iteraciones = {}
    run_original = cvoa_local.CVOA.run

    def run_espia(self):
        resultado = run_original(self)
        iteraciones["hechas"] = self.time
        return resultado

    cvoa_local.CVOA.run = run_espia
    try:
        dominio, fitness = _dominio_y_fitness_de_prueba()
        cvoa_launcher([StrainProperties(strain_id="S1", pandemic_duration=4)],
                      dominio, fitness, seed=0)
    finally:
        cvoa_local.CVOA.run = run_original

    # Exactamente las 4 declaradas: ni muere antes, que es F-23, ni hace una de mas. Hasta
    # F-69 la cepa hacia pandemic_duration + 1 y este test pedia > 4.
    assert iteraciones["hechas"] == 4, (
        f"la cepa se detuvo en la iteracion {iteraciones['hechas']} de las 4 "
        "declaradas en pandemic_duration"
    )


def test_f23_el_estancamiento_si_detiene_la_cepa_cuando_se_pide():
    """La condicion no se elimina, se convierte en lo que decia ser: una parada por
    estancamiento, y ahora es opcional."""
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties

    propiedades = StrainProperties()
    assert propiedades.max_iterations_without_improvement is None

    # Y se puede pedir sin romper la construccion posicional que ya existia.
    con_parada = StrainProperties(strain_id="S1", max_iterations_without_improvement=2)
    assert con_parada.max_iterations_without_improvement == 2
    assert con_parada.pandemic_duration == StrainProperties().pandemic_duration


def test_f23_el_tiempo_de_ejecucion_se_reporta_en_segundos():
    """La segunda mitad: `timedelta(milliseconds=t2 - t1)` sobre un `time()` que da
    segundos reportaba una duracion mil veces mas corta."""
    fuente = pathlib.Path(
        importlib.util.find_spec("metagen.metaheuristics.cvoa.local_launcher").origin
    ).read_text()
    fuente_distribuida = pathlib.Path(
        importlib.util.find_spec("metagen.metaheuristics.cvoa.distributed_launcher").origin
    ).read_text()

    for texto in (fuente, fuente_distribuida):
        assert "timedelta(seconds=t2 - t1)" in texto
        assert "timedelta(milliseconds=" not in texto


# --------------------------------------------------------------------------
# Duplicacion (A-09)
# --------------------------------------------------------------------------


def _fuente(modulo: str) -> str:
    return pathlib.Path(importlib.util.find_spec(modulo).origin).read_text()


def test_a09_hay_una_sola_implementacion_de_local_search():
    """A-09: `tools.py` y `mm_tools.py` llevaban la misma `local_search`, identica
    byte a byte. La de `tools.py` no la usaba nadie y la de `mm_tools.py` si, asi
    que la copia viva estaba en el modulo especifico del memetico."""
    from metagen.metaheuristics import tools
    from metagen.metaheuristics.memetic import memetic_tools as mm_tools

    assert mm_tools.local_search is tools.local_search


def test_a09_los_dos_cvoa_exponen_los_mismos_metodos():
    """A-09 sigue abierto: los dos CVOA siguen duplicados a proposito, y su
    reestructuracion se hara aislada. Mientras tanto, esto detecta que se le anada
    o se le quite un metodo a uno y no al otro.
    """
    import ast

    def metodos(modulo, clase):
        arbol = ast.parse(_fuente(modulo))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.ClassDef) and nodo.name == clase:
                return {m.name for m in nodo.body if isinstance(m, ast.FunctionDef)}
        raise AssertionError(f"no se encontro la clase {clase} en {modulo}")

    distribuido = metodos("metagen.metaheuristics.cvoa.distributed_cvoa", "DistributedCVOA")

    # Desde A-09 DistributedCVOA es CVOA con distributed=True: solo puede tener un
    # constructor. Cualquier otro metodo seria la duplicacion volviendo.
    assert distribuido <= {"__init__"}, (
        f"DistributedCVOA reimplementa {sorted(distribuido - {'__init__'})}: hay una sola cepa")
    arbol = ast.parse(_fuente("metagen.metaheuristics.cvoa.distributed_cvoa"))
    bases = [b.id for n in ast.walk(arbol) if isinstance(n, ast.ClassDef) and n.name == "DistributedCVOA"
             for b in n.bases if isinstance(b, ast.Name)]
    assert bases == ["CVOA"], f"DistributedCVOA hereda de {bases}, no de CVOA"


def test_a09_hay_una_sola_implementacion_de_la_cepa():
    """Una divergencia real que dejo la duplicacion: el gemelo distribuido imprimia
    el informe de iteracion dos veces. No era solo ruido: cada uno hace un `ray.get`
    entre procesos, y la f-string se evalua aunque el nivel de log lo descarte. Desde
    A-09 el informe y el paso de contagio se escriben una sola vez, en cvoa_local: ni
    cvoa_distributed ni las herramientas de Ray los repiten."""
    local = _fuente("metagen.metaheuristics.cvoa.cvoa")
    distribuido = _fuente("metagen.metaheuristics.cvoa.distributed_cvoa")
    herramientas_ray = _fuente("metagen.metaheuristics.cvoa.ray_tools")

    assert local.count("Iteration #") == 1, "el informe de iteracion se escribe una vez"
    assert "Iteration #" not in distribuido and "Iteration #" not in herramientas_ray
    # El sorteo del aislamiento es la huella del paso de contagio: solo en un sitio.
    sorteo = "get_rng().random() < strain_properties.p_isolation"
    assert local.count(sorteo) == 1
    assert sorteo not in distribuido and sorteo not in herramientas_ray


# --------------------------------------------------------------------------
# Documentacion
# --------------------------------------------------------------------------


def _bloque_de_codigo(modulo: str) -> str:
    """Extrae el `.. code-block:: python` de la docstring de clase de un modulo."""
    origen = pathlib.Path(importlib.util.find_spec(modulo).origin).read_text()
    inicio = origen.index(".. code-block:: python")
    inicio = origen.index("\n", inicio) + 1
    fin = origen.index('"""', inicio)
    lineas = [linea[8:] if linea.startswith(" " * 8) else linea
              for linea in origen[inicio:fin].splitlines()]
    return "\n".join(lineas)


@pytest.mark.parametrize("modulo", [
    "metagen.metaheuristics.random_search.random_search",
    "metagen.metaheuristics.tpe.tpe",
    "metagen.metaheuristics.memetic.memetic",
    "metagen.metaheuristics.cvoa.cvoa",
    "metagen.metaheuristics.cvoa.probabilistic_cvoa",
    "metagen.metaheuristics.tabu_search.tabu_search",
    "metagen.metaheuristics.tpe.kernel_tpe",
    "metagen.metaheuristics.genetic.genetic_algorithm",
    "metagen.metaheuristics.genetic.steady_state_genetic_algorithm",
    "metagen.metaheuristics.simulated_annealing.simulated_annealing",
    "metagen.metaheuristics.hill_climbing.hill_climbing",
])
def test_p10_los_ejemplos_de_las_docstrings_usan_la_api_de_verdad(modulo, monkeypatch):
    """P-10: los ejemplos publicados llamaban a `domain.defineInteger(0, 1)`, que no
    existe —el metodo es `define_integer(nombre, min, max)`—, el de CVOA importaba
    `CVOA`, que no se exporta, y usaba `CVOA.initialize_pandemic(...)` de una version
    anterior. Son las paginas que publica readthedocs.

    Se ejecuta el ejemplo entero salvo la optimizacion: `run()` y `cvoa_launcher` se
    sustituyen por dobles. Correrlos de verdad son decenas de miles de evaluaciones
    (y minutos, en CVOA), y la busqueda en si no es donde estaban los fallos: lo que
    aqui se comprueba es que los imports resuelven, que los metodos del dominio
    existen y que los constructores aceptan lo que el ejemplo les pasa.
    """
    from metagen.metaheuristics import base as base_module

    monkeypatch.setattr(base_module.Metaheuristic, "run", lambda self: None)

    lanzamientos = []
    import metagen.metaheuristics as paquete
    monkeypatch.setattr(
        paquete, "cvoa_launcher",
        lambda strains, domain, fitness_function, **kwargs: lanzamientos.append(
            (strains, domain, fitness_function)))

    exec(compile(_bloque_de_codigo(modulo), f"<ejemplo de {modulo}>", "exec"), {})


def _dominio_y_fitness_de_prueba():
    """Dominio minimo con una variable real y una entera, y su fitness."""
    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_integer("n", 0, 100)
    return dominio, lambda solucion: (solucion["x"] - 1.234) ** 2 + abs(solucion["n"] - 42)


def test_a06_la_misma_semilla_reproduce_la_ejecucion():
    """A-06: sin control de semilla no se podia repetir una ejecucion.

    Se comprueban los dos generadores, porque MetaGen esta partido: TPE tira de
    NumPy y el resto de la libreria del `random` de la biblioteca estandar. Una
    sola semilla tiene que cubrir ambos.
    """
    from metagen.metaheuristics import RandomSearch, TPE

    dominio, fitness = _dominio_y_fitness_de_prueba()
    primera = RandomSearch(dominio, fitness, population_size=5, max_iterations=4, seed=7).run()
    segunda = RandomSearch(dominio, fitness, population_size=5, max_iterations=4, seed=7).run()
    assert primera.get_fitness() == segunda.get_fitness(), (
        "dos ejecuciones con la misma semilla han dado resultados distintos"
    )

    dominio, fitness = _dominio_y_fitness_de_prueba()
    una = TPE(dominio, fitness, max_iterations=3, warmup_iterations=2,
              candidate_pool_size=4, seed=5).run()
    otra = TPE(dominio, fitness, max_iterations=3, warmup_iterations=2,
               candidate_pool_size=4, seed=5).run()
    assert una.get_fitness() == otra.get_fitness(), (
        "TPE no es reproducible: la semilla no alcanza al generador de NumPy"
    )


def test_a06_semillas_distintas_dan_ejecuciones_distintas():
    """A-06: la semilla tiene que sembrar de verdad, no quedarse en un adorno."""
    from metagen.metaheuristics import RandomSearch

    dominio, fitness = _dominio_y_fitness_de_prueba()
    una = RandomSearch(dominio, fitness, population_size=5, max_iterations=4, seed=7).run()
    otra = RandomSearch(dominio, fitness, population_size=5, max_iterations=4, seed=99).run()
    assert una.get_fitness() != otra.get_fitness(), (
        "dos semillas distintas han dado el mismo resultado: la semilla no se aplica"
    )


_GUION_F07 = """
import sys

def hook_de_la_aplicacion(tipo, excepcion, traza):
    pass

sys.excepthook = hook_de_la_aplicacion

import metagen
import metagen.framework

print(sys.excepthook is hook_de_la_aplicacion)
"""


def test_f07_importar_metagen_no_toca_el_excepthook_del_proceso():
    """F-07: metagen/__init__.py instalaba su propio sys.excepthook al importarse.

    Hace falta un subproceso: dentro de la sesion de pytest el paquete ya esta
    importado y el hook ya estaria puesto.

    Se importa `metagen.framework`, no `metagen.metaheuristics`: ese arrastra Ray,
    que instala su propio excepthook. Eso es cosa de Ray, no de MetaGen.
    """
    resultado = subprocess.run(
        [sys.executable, "-c", _GUION_F07],
        capture_output=True,
        text=True,
    )
    assert resultado.returncode == 0, f"{resultado.stdout}{resultado.stderr}"
    assert resultado.stdout.strip() == "True", (
        "importar MetaGen ha reemplazado el sys.excepthook de quien lo importa"
    )


_GUION_F26 = """
from metagen.framework import Domain, Solution
from metagen.framework.rng import set_seed

set_seed(7)
dominio = Domain()
for nombre in ("a", "b", "c", "d", "e", "f"):
    dominio.define_real(nombre, -5.0, 5.0)
solucion = Solution(dominio)
for _ in range(5):
    solucion.mutate()
print([round(solucion[n], 6) for n in ("a", "b", "c", "d", "e", "f")])
"""


def test_f26_la_misma_semilla_reproduce_entre_procesos():
    """F-26: Solution.mutate recorria un `set` de nombres de variable.

    El orden de iteracion de un conjunto de cadenas sigue a sus hashes, que Python
    aleatoriza en cada arranque, y ese orden decide que sorteo le toca a cada
    variable. Por eso hay que cruzar la frontera del proceso para verlo: dentro de
    una misma ejecucion el fallo es invisible.

    Se fijan dos PYTHONHASHSEED distintos en vez de confiar en los aleatorios, para
    que el test sea determinista y no acierte o falle por suerte. Se comparan las
    variables una a una: un agregado como la suma no lo detecta, porque los valores
    sorteados son los mismos y lo unico que cambia es a quien le toca cada uno.
    """
    salidas = []
    for semilla_de_hash in ("0", "1"):
        entorno = dict(os.environ, PYTHONHASHSEED=semilla_de_hash)
        resultado = subprocess.run(
            [sys.executable, "-c", _GUION_F26],
            capture_output=True,
            text=True,
            env=entorno,
        )
        assert resultado.returncode == 0, (
            f"el subproceso con PYTHONHASHSEED={semilla_de_hash} fallo:\n"
            f"{resultado.stdout}{resultado.stderr}"
        )
        salidas.append(resultado.stdout.strip())

    assert salidas[0] == salidas[1], (
        "la misma semilla da resultados distintos en dos procesos:\n"
        f"  PYTHONHASHSEED=0 -> {salidas[0]}\n"
        f"  PYTHONHASHSEED=1 -> {salidas[1]}"
    )


def test_a06_metagen_no_toca_el_generador_global_del_usuario():
    """A-06: MetaGen usa sus propios generadores, no el `random` del proceso.

    Es la diferencia entre sembrar MetaGen y llamar a `random.seed()`: lo segundo
    reconfiguraria tambien el codigo de quien nos llama.
    """
    from metagen.metaheuristics import RandomSearch

    dominio, fitness = _dominio_y_fitness_de_prueba()

    random.seed(1234)
    esperado = [random.random() for _ in range(3)]

    random.seed(1234)
    RandomSearch(dominio, fitness, population_size=5, max_iterations=3, seed=7).run()
    obtenido = [random.random() for _ in range(3)]

    assert esperado == obtenido, (
        "ejecutar una metaheuristica ha alterado el estado del `random` global"
    )


def test_p06_el_workflow_de_ci_ejecuta_la_suite_que_debe_estar_verde():
    """P-06: no habia `.github/workflows`, asi que nada comprobaba la suite al
    subir cambios.

    Se comprueba el contenido del workflow, no solo su existencia. Tres cosas
    tienen que seguir siendo ciertas o el CI deja de servir para lo que se monto:

    - ejecuta la suite que debe estar verde;
    - instala el extra `test`, que es donde se declara lo que la suite necesita
      y el paquete no (hoy `scikit-learn`, para el banco; fue `pytest-csv-params`
      mientras hubo tests dirigidos por CSV);
    - **no** instala los extras opcionales en el job `tests`, para que la suite
      siga recolectando y pasando sin ellos (P-04);
    - y tiene un job `extras` que si instala Ray y ejecuta `test_extras.py` y la
      suite de regresion, para que lo que necesita Ray corra en algun sitio. Desde
      OF-04 (10 de noviembre de 2026) los ejecuta con el arbol entero, sin ignorar mas
      que el banco aritmetico, y falla si se salta un test que no sea de TensorFlow:
      la lista de ficheros a mano dejaba tests con Ray, TensorBoard y NetCDF-4 sin
      correr en ningun sitio. Se comprueba la intencion, no como se escriba.

    Y desde que P-11 cerro, el job de mypy **bloquea**: el `continue-on-error` que lo
    hacia informativo mientras quedaban errores no puede volver.
    """
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    workflow = repo_root / ".github" / "workflows" / "ci.yml"
    assert workflow.is_file(), f"no existe el workflow de CI en {workflow}"

    texto = workflow.read_text(encoding="utf-8")
    assert "continue-on-error" not in texto, (
        "el job de mypy vuelve a ser informativo: P-11 lo dejo bloqueante")

    assert "pytest test" in texto, (
        "el workflow no ejecuta la suite que debe estar verde"
    )

    instalaciones = [
        linea.strip()
        for linea in texto.splitlines()
        if "pip install" in linea
    ]
    # Por el extra que lo declara desde P-08, o por su nombre. Lo que se protege
    # es que el CI acabe teniendo lo que la suite necesita, no como se escriba.
    por_el_extra = any("[test]" in linea for linea in instalaciones) and any(
        "scikit-learn" in r for r in _extra_test_de_setup_cfg())
    por_el_nombre = any("scikit-learn" in linea for linea in instalaciones)
    assert por_el_extra or por_el_nombre, (
        "el CI no acaba con scikit-learn: el problema de hiperparametros del banco "
        "no se podria ejecutar"
    )

    def bloque_del_job(nombre: str) -> str:
        lineas = texto.splitlines()
        inicio = next(i for i, l in enumerate(lineas) if l.rstrip() == f"  {nombre}:")
        fin = next((i for i in range(inicio + 1, len(lineas))
                    if lineas[i].startswith("  ") and not lineas[i].startswith("   ")
                    and lineas[i].strip().endswith(":")), len(lineas))
        return "\n".join(lineas[inicio:fin])

    en_tests = [
        linea.strip()
        for linea in bloque_del_job("tests").splitlines()
        if "pip install" in linea
    ]
    extras = [
        linea
        for linea in en_tests
        for extra in ("ray", "tensorflow", "[all]", "[distributed]")
        if extra in linea
    ]
    assert not extras, (
        "el job `tests` instala extras opcionales, y la suite tiene que recolectar y "
        f"pasar sin ellos (P-04): {extras}"
    )

    en_extras = bloque_del_job("extras")
    instala_extras = [linea for linea in en_extras.splitlines()
                      if "pip install" in linea and not linea.strip().startswith("#")]
    assert any(extra in linea for linea in instala_extras for extra in ("[distributed]", "[all]", ",all]", " ray")), (
        "el job `extras` no instala Ray: lo que necesita Ray no corre en ningun sitio")
    ejecuciones = [linea.strip() for linea in en_extras.splitlines()
                   if linea.strip().startswith("pytest ")]
    arbol_entero = [linea for linea in ejecuciones if re.match(r"pytest test(\s|$)", linea)]
    por_nombre = any("test_extras.py" in linea for linea in ejecuciones) and any(
        "test/regression" in linea for linea in ejecuciones)
    assert arbol_entero or por_nombre, (
        "el job `extras` no ejecuta test_extras.py y la suite de regresion")
    for linea in arbol_entero:
        ignorados = re.findall(r"--ignore=(\S+)", linea) + re.findall(r"--deselect[= ](\S+)", linea)
        assert ignorados in ([], ["test/metaheuristics/test_behavior.py"]), (
            f"el job `extras` deja fuera mas que el banco aritmetico: {ignorados}")
        assert " -k " not in linea and " -m " not in linea, (
            f"el job `extras` filtra el arbol con -k o -m: {linea}")
    if arbol_entero:
        assert re.search(r'grep "\^SKIPPED".*\|\s*grep -v -i tensorflow', en_extras), (
            "el job `extras` no falla cuando se salta un test que no es de TensorFlow: "
            "un test que se salta alli no corre en ningun sitio")

    for version in ("3.10", "3.11", "3.12"):
        assert f'"{version}"' in texto, (
            f"la matriz del CI no cubre Python {version}, dentro del "
            "requires-python >=3.10 declarado en pyproject.toml"
        )


# --------------------------------------------------------------------------------
# A-01 · Sin seleccion de padres: todos los cruces usan la misma pareja
# --------------------------------------------------------------------------------

def _dominio_ga():
    """Dominio de dos variables reales con el conector que sabe cruzar."""
    from metagen.metaheuristics import GAConnector

    dominio = Domain(connector=GAConnector())
    dominio.define_real("x", -5.12, 5.12)
    dominio.define_real("y", -5.12, 5.12)
    return dominio, lambda solucion: solucion["x"] ** 2 + solucion["y"] ** 2


def test_a01_el_torneo_no_es_seleccion_por_truncamiento():
    """A-01: coger siempre a los dos mejores es truncamiento con el corte mas
    agresivo posible. El torneo tiene que poder devolver a otro."""
    from metagen.framework.rng import set_seed
    from metagen.metaheuristics.genetic.genetic_tools import tournament_selection

    dominio, _ = _dominio_ga()
    poblacion = []
    for posicion in range(10):
        individuo = Solution(dominio)
        individuo.set_fitness(float(posicion))      # el 0 es el mejor
        poblacion.append(individuo)

    set_seed(0)
    elegidos = {tournament_selection(poblacion).get_fitness() for _ in range(50)}

    assert len(elegidos) > 1, (
        f"el torneo devuelve siempre al mismo individuo: {elegidos}"
    )
    assert max(elegidos) < 9.0, (
        "el torneo no ejerce ninguna presion: llega a devolver al peor de los diez"
    )


@pytest.mark.parametrize("nombre", ["GA", "Memetic"])
def test_a01_los_cruces_de_una_generacion_no_usan_la_misma_pareja(nombre, monkeypatch):
    """A-01: `best_parents` se calculaba fuera del bucle, asi que los cinco cruces de
    cada generacion se hacian entre los dos mismos individuos. Medido antes del
    arreglo: una sola pareja en las cinco, la poblacion pasaba de 10 puntos distintos
    a 2, y desde la segunda generacion los dos padres eran el mismo punto, con lo que
    el cruce devolvia al padre y dejaba de recombinar."""
    # GA y Memetic crian con genetic_tools.breed_children, que la llama desde alli (F-78).
    import metagen.metaheuristics.genetic.genetic_tools as modulo
    from metagen.metaheuristics import GA, Memetic

    original = modulo.yield_two_children
    parejas = []

    def espia(padres, mutation_rate, fitness_function, *resto, **opciones):
        parejas.append((id(padres[0]), id(padres[1])))
        return original(padres, mutation_rate, fitness_function, *resto, **opciones)

    monkeypatch.setattr(modulo, "yield_two_children", espia)

    dominio, fitness = _dominio_ga()
    if nombre == "GA":
        algoritmo = GA(dominio, fitness, population_size=10, max_iterations=3, seed=0)
    else:
        algoritmo = Memetic(dominio, fitness, population_size=10, max_iterations=3,
                            neighbor_population_size=3, seed=0)
    algoritmo.run()

    primera_generacion = parejas[:4]          # (population_size - 2) / 2 cruces (F-78)
    assert len(set(primera_generacion)) > 1, (
        f"{nombre} cruza la misma pareja en todos los cruces de una generacion: "
        f"{primera_generacion}"
    )


def test_a01_ssga_no_cruza_un_punto_consigo_mismo_casi_siempre(monkeypatch):
    """A-01 en SSGA, que llega por otra via. Solo hace un cruce por iteracion, asi que
    no le aplica lo de «los cinco cruces usan la misma pareja»; lo que hacia era coger
    siempre al mejor y al segundo, que es truncamiento con el corte mas agresivo
    posible. Medido antes del arreglo: desde la tercera iteracion los dos padres eran
    el mismo punto y ahi se quedaba, 13 de 15 cruces, con lo que el cruce devolvia ese
    punto dos veces y la guarda `if child1 != child2` descartaba la iteracion entera
    el 62 % de las veces.

    El reemplazo steady state no se toca: lo que hace steady state a este algoritmo es
    que solo se sustituyan los dos peores, no como se eligen los padres.
    """
    import metagen.metaheuristics.genetic.steady_state_genetic_algorithm as modulo
    from metagen.metaheuristics import SSGA

    original = modulo.yield_two_children
    parejas = []

    def espia(padres, mutation_rate, fitness_function, *resto):
        parejas.append(tuple(
            tuple(round(padre[nombre], 9) for nombre in ("x", "y")) for padre in padres))
        return original(padres, mutation_rate, fitness_function, *resto)

    monkeypatch.setattr(modulo, "yield_two_children", espia)

    dominio, fitness = _dominio_ga()
    SSGA(dominio, fitness, population_size=10, max_iterations=15, seed=0).run()

    mismo_punto = sum(1 for padre, madre in parejas if padre == madre)
    assert mismo_punto < len(parejas) / 2, (
        f"SSGA cruza un punto consigo mismo en {mismo_punto} de los {len(parejas)} "
        "cruces, asi que el cruce no recombina nada"
    )


# --------------------------------------------------------------------------------
# F-32 · El alteration_limit por defecto es absoluto, no relativo al dominio
# --------------------------------------------------------------------------------

def _salto_maximo(bajo, alto, alteration_limit, variable="x", muestras=2000):
    """Lo mas lejos que una mutacion mueve una variable desde el centro de su rango."""
    from metagen.framework.rng import set_seed

    dominio = Domain()
    dominio.define_real(variable, bajo, alto)
    set_seed(0)
    solucion = Solution(dominio)
    centro = (bajo + alto) / 2
    saltos = []
    for _ in range(muestras):
        solucion.set(variable, centro)
        solucion.mutate(alteration_limit=alteration_limit)
        saltos.append(abs(solucion[variable] - centro))
    return max(saltos)


def test_f32_el_vecindario_por_defecto_escala_con_el_dominio():
    """F-32: los tres algoritmos con busqueda local traian `alteration_limit=1.0`, un
    valor absoluto. Ese 1.0 es el 9.8 % del rango en [-5.12, 5.12] y el 0.083 % en
    [-600, 600], asi que en el segundo la busqueda local no llegaba a ninguna parte:
    HillClimbing y el memetico caian por debajo del muestreo aleatorio en Griewank y
    Schwefel, que son los dos dominios anchos."""
    from metagen.metaheuristics import HillClimbing

    dominio, fitness = _dominio_y_fitness_de_prueba()
    por_defecto = HillClimbing(dominio, fitness).alteration_limit

    for bajo, alto in ((-5.12, 5.12), (-600.0, 600.0)):
        fraccion = _salto_maximo(bajo, alto, por_defecto) / (alto - bajo)
        assert fraccion == pytest.approx(0.2, abs=0.02), (
            f"en [{bajo}, {alto}] el vecindario por defecto es el {100 * fraccion:.3f} % "
            "del rango, cuando deberia ser el mismo porcentaje en todos los dominios"
        )


def test_f32_cada_variable_resuelve_el_limite_con_su_propio_rango():
    """La otra mitad, y la que importa para el caso de uso que vende el paquete: el
    limite es un solo numero que `Solution.mutate` reparte a todas las variables, y en
    un dominio de hiperparametros las variables no tienen la misma anchura. Con el 1.0
    de antes, un real en [0, 1] saltaba hasta el 50 % de su rango —volver a sortearlo—
    mientras un entero en [1, 1000] se movia 1 de 999 y estaba practicamente congelado.
    """
    from metagen.framework import RelativeAlteration
    from metagen.framework.rng import set_seed

    dominio = Domain()
    dominio.define_real("learning_rate", 0.0, 1.0)
    dominio.define_integer("n_estimators", 1, 1000)

    set_seed(0)
    solucion = Solution(dominio)
    saltos = {"learning_rate": [], "n_estimators": []}
    for _ in range(3000):
        solucion.set("learning_rate", 0.5)
        solucion.set("n_estimators", 500)
        solucion.mutate(alteration_limit=RelativeAlteration(0.2))
        saltos["learning_rate"].append(abs(solucion["learning_rate"] - 0.5))
        saltos["n_estimators"].append(abs(solucion["n_estimators"] - 500))

    for variable, rango in (("learning_rate", 1.0), ("n_estimators", 999)):
        fraccion = max(saltos[variable]) / rango
        assert fraccion == pytest.approx(0.2, abs=0.02), (
            f"{variable} se mueve el {100 * fraccion:.2f} % de su rango, no el 20 %: "
            "el limite no se esta resolviendo con los limites de cada variable"
        )


def test_f32_un_numero_sigue_significando_un_limite_absoluto():
    """Lo que no debe cambiar. Quien pase un numero sigue pidiendo esas unidades, en
    cualquier dominio, y `None` sigue siendo el dominio entero."""
    for bajo, alto in ((-5.12, 5.12), (-600.0, 600.0)):
        assert _salto_maximo(bajo, alto, 1.0) == pytest.approx(1.0, abs=0.01), (
            "un alteration_limit numerico ha dejado de ser un limite absoluto"
        )
        entero = _salto_maximo(bajo, alto, None) / (alto - bajo)
        assert entero > 0.45, (
            f"sin limite la mutacion deberia alcanzar todo el dominio, y llega al "
            f"{100 * entero:.1f} % desde el centro"
        )


# --------------------------------------------------------------------------------
# F-30 · La temperatura de SA no llega a enfriarse: es un paseo aleatorio
# --------------------------------------------------------------------------------

def test_f30_la_temperatura_recorre_su_rango_en_las_iteraciones_disponibles():
    """F-30: con `initial_temp=50`, `cooling_rate=0.99` y `max_iterations=20`, la
    temperatura acababa en 40.9 y llegar a 0.1 habria exigido 618 iteraciones, treinta
    veces el presupuesto. A esas temperaturas el criterio de Metropolis no discrimina:
    medido sobre las nueve funciones, SA aceptaba entre el 8.8 % de los empeoramientos
    (Schwefel) y el 99.6 % (Michalewicz) sin que nada en su configuracion lo dijera.
    Ahora la tasa se deriva del presupuesto, asi que la temperatura llega al suelo
    cualquiera que sea el numero de iteraciones."""
    from metagen.metaheuristics import SA

    dominio, fitness = _dominio_y_fitness_de_prueba()

    for iteraciones in (10, 20, 100):
        algoritmo = SA(dominio, fitness, max_iterations=iteraciones, seed=0)
        algoritmo.run()
        assert algoritmo.current_temp == pytest.approx(algoritmo.T_min), (
            f"con {iteraciones} iteraciones la temperatura acaba en "
            f"{algoritmo.current_temp}, no en el suelo {algoritmo.T_min}: el "
            "enfriamiento no esta ligado al presupuesto"
        )


def test_f30_una_tasa_de_enfriamiento_dada_a_mano_se_respeta():
    """Lo que no debe cambiar: quien pase su propia tasa sigue mandando."""
    from metagen.metaheuristics import SA

    dominio, fitness = _dominio_y_fitness_de_prueba()
    algoritmo = SA(dominio, fitness, max_iterations=20, cooling_rate=0.99, seed=0)
    assert algoritmo.cooling_rate == 0.99


def test_f30_cada_run_arranca_a_la_misma_temperatura():
    """`current_temp` solo se fijaba en el constructor, asi que un segundo `run()`
    continuaba donde lo dejo el primero. No se notaba mientras el enfriamiento apenas
    se movia; con una temperatura que llega al suelo, romperia la garantia de A-06 de
    que una semilla reproduce una ejecucion."""
    from metagen.metaheuristics import SA

    dominio, fitness = _dominio_y_fitness_de_prueba()
    # Una tasa que si llega al suelo: con la de 0.99 de antes la temperatura apenas
    # se movia entre ejecuciones y el fallo quedaba invisible.
    algoritmo = SA(dominio, fitness, max_iterations=10, initial_temp=50.0,
                   cooling_rate=0.2, seed=3)

    primera = algoritmo.run().get_fitness()
    segunda = algoritmo.run().get_fitness()

    assert primera == segunda, (
        f"la misma semilla da {primera} y luego {segunda}: la segunda ejecucion "
        "hereda la temperatura de la primera"
    )


# --------------------------------------------------------------------------------
# F-33 · El cruce es uniforme: sobre variables reales no crea ningun valor nuevo
# --------------------------------------------------------------------------------

def _padres_de_todos_los_tipos():
    """Un dominio con cada tipo del framework, y dos padres inicializados."""
    from metagen.metaheuristics import GAConnector
    from metagen.metaheuristics.genetic.genetic_tools import GASolution

    dominio = Domain(connector=GAConnector())
    dominio.define_integer("n", 0, 1000)
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_categorical("c", ["a", "b", "c"])
    dominio.define_group("g")
    dominio.define_real_in_group("g", "gx", -5.0, 5.0)
    dominio.define_static_structure("s", 3)
    dominio.set_structure_to_real("s", -5.0, 5.0)

    set_seed(0)
    padre = GASolution(dominio, connector=dominio.get_connector())
    madre = GASolution(dominio, connector=dominio.get_connector())
    padre.initialize()
    madre.initialize()
    return padre, madre


def test_f33_el_cruce_produce_valores_que_no_tenia_ningun_padre():
    """F-33: cada rama del cruce copiaba el valor de uno de los dos padres, asi que la
    descendencia solo podia contener valores que la poblacion ya tenia y todo valor
    nuevo dependia de una mutacion al 0.1. Medido antes del arreglo sobre un dominio
    con los seis tipos: 600 hijos, cero valores nuevos, en las seis posiciones."""
    padre, madre = _padres_de_todos_los_tipos()

    nuevos = {"n": 0, "x": 0, "g.gx": 0, "s": 0}
    for _ in range(200):
        for hijo in padre.crossover(madre):
            if hijo["n"] not in (padre["n"], madre["n"]):
                nuevos["n"] += 1
            if hijo["x"] not in (padre["x"], madre["x"]):
                nuevos["x"] += 1
            if hijo["g"]["gx"] not in (padre["g"]["gx"], madre["g"]["gx"]):
                nuevos["g.gx"] += 1
            de_los_padres = padre["s"] + madre["s"]
            if any(v not in de_los_padres for v in hijo["s"]):
                nuevos["s"] += 1

    for variable, cuenta in nuevos.items():
        assert cuenta > 200, (
            f"{variable}: solo {cuenta} de 400 hijos traen un valor que no estaba en "
            "ninguno de los padres, asi que el cruce sigue barajando en vez de mezclar"
        )


def test_f33_la_categorica_se_sigue_intercambiando_entera():
    """Lo que NO debe cambiar: entre dos categorias no hay mezcla posible, asi que una
    categorica se sigue heredando de un padre o del otro, nunca inventada."""
    padre, madre = _padres_de_todos_los_tipos()

    for _ in range(200):
        for hijo in padre.crossover(madre):
            assert hijo["c"] in (padre["c"], madre["c"]), (
                f"la categorica vale {hijo['c']}, que no es de ninguno de los padres")


def test_f33_el_cruce_no_se_sale_del_dominio():
    """El operador ensancha el intervalo de los padres, asi que puede apuntar fuera del
    dominio; tiene que recortarse. Con los padres pegados a los extremos es cuando mas
    se nota."""
    from metagen.metaheuristics import GAConnector
    from metagen.metaheuristics.genetic.genetic_tools import GASolution

    dominio = Domain(connector=GAConnector())
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_integer("n", 0, 100)

    set_seed(1)
    padre = GASolution(dominio, connector=dominio.get_connector())
    madre = GASolution(dominio, connector=dominio.get_connector())
    padre.set("x", -5.0)
    padre.set("n", 0)
    madre.set("x", 5.0)
    madre.set("n", 100)

    for _ in range(300):
        for hijo in padre.crossover(madre):
            assert -5.0 <= hijo["x"] <= 5.0, f"x se ha salido del dominio: {hijo['x']}"
            assert 0 <= hijo["n"] <= 100, f"n se ha salido del dominio: {hijo['n']}"


# --------------------------------------------------------------------------------
# F-34 · get_builtin del conector falla con cualquier estructura
# --------------------------------------------------------------------------------

def test_f34_get_builtin_acepta_una_estructura():
    """F-34: el conector registra las estructuras como `(Structure, 'static')` y
    `(Structure, 'dynamic')`, porque un `list` mapea a las dos definiciones. Pero
    `get_builtin`, cuando recibe una instancia, construye la clave con la clase pelada,
    que no esta en el registro.

    Su unico llamante lo sorteaba envolviendo la estructura a mano en una tupla con
    'static' fijo, incluso para las dinamicas; `F-33` elimino esa llamada, asi que el
    bug queda en la superficie publica de `BaseConnector`, que es el punto de extension
    del framework.
    """
    from metagen.framework import BaseConnector

    dominio = Domain()
    dominio.define_static_structure("s", 3)
    dominio.set_structure_to_real("s", 0.0, 1.0)
    dominio.define_dynamic_structure("v", 2, 4)
    dominio.set_structure_to_integer("v", 0, 5)

    set_seed(0)
    solucion = Solution(dominio)
    conector = BaseConnector()

    for variable in ("s", "v"):
        assert conector.get_builtin(solucion.get(variable)) is list, (
            f"get_builtin no reconoce la estructura {variable}"
        )
    # Y la clase pelada, sin discriminador: las dos variantes dan list.
    assert conector.get_builtin(type(solucion.get("s"))) is list, (
        "get_builtin no reconoce la clase Structure sin discriminador"
    )


# --------------------------------------------------------------------------------
# F-35 · TPE registra la estructura dinamica y revienta al usarla
# --------------------------------------------------------------------------------

def test_f35_tpe_acepta_una_estructura_dinamica():
    """F-35: TPEConnector es el unico conector, junto al base, que registra la variante
    dinamica, y el unico que revienta al usarla: `TPEStructure.resample` recorre sus
    propias posiciones y pide `val.get(i)` a las mejores y peores soluciones, que con
    una estructura dinamica pueden ser mas cortas. RandomSearch, HillClimbing y SA
    manejan el mismo dominio sin problema."""
    from metagen.metaheuristics import TPE

    dominio = Domain()
    dominio.define_dynamic_structure("v", 1, 6)
    dominio.set_structure_to_real("v", -3.0, 3.0)

    def fitness(solucion):
        return sum(x ** 2 for x in solucion["v"]) + 0.1 * len(solucion["v"])

    mejor = TPE(dominio, fitness, max_iterations=5, warmup_iterations=3, seed=0).run()
    assert 1 <= len(mejor["v"]) <= 6


# --------------------------------------------------------------------------------
# F-31 · Los geneticos no admiten estructuras dinamicas: el cruce no existe
# --------------------------------------------------------------------------------

def test_f31_los_geneticos_admiten_una_estructura_dinamica():
    """F-31: con GAConnector ni siquiera se podia declarar una estructura dinamica
    —fallaba al definir el dominio— porque el conector no registraba la variante, y
    no la registraba porque el cruce para longitudes variables era un
    `NotImplementedError`. Ahora se registra y los tres geneticos corren con ella."""
    from metagen.metaheuristics import GA, SSGA, GAConnector, Memetic

    dominio = Domain(connector=GAConnector())
    dominio.define_dynamic_structure("v", 2, 7)
    dominio.set_structure_to_real("v", -3.0, 3.0)

    def fitness(solucion):
        return sum(x ** 2 for x in solucion["v"]) + 0.1 * len(solucion["v"])

    for algoritmo in (GA(dominio, fitness, population_size=6, max_iterations=4, seed=0),
                      SSGA(dominio, fitness, population_size=6, max_iterations=4, seed=0),
                      Memetic(dominio, fitness, population_size=6, max_iterations=4,
                              neighbor_population_size=2, seed=0)):
        mejor = algoritmo.run()
        assert 2 <= len(mejor["v"]) <= 7, (
            f"{type(algoritmo).__name__} devuelve una estructura de longitud invalida")


def test_f31_el_cruce_de_longitud_variable_crea_longitudes_nuevas_y_validas():
    """La otra mitad: el operador es corte y empalme, elegido por medicion porque
    recombina las longitudes ademas de los valores. De dos padres de longitudes 2 y 7
    tienen que salir hijos de longitudes intermedias, y nunca fuera de [2, 7]."""
    from metagen.metaheuristics import GAConnector
    from metagen.metaheuristics.genetic.genetic_tools import GASolution

    dominio = Domain(connector=GAConnector())
    dominio.define_dynamic_structure("v", 2, 7)
    dominio.set_structure_to_real("v", -3.0, 3.0)

    set_seed(1)
    padre = GASolution(dominio, connector=dominio.get_connector())
    madre = GASolution(dominio, connector=dominio.get_connector())
    # Lengths fixed by hand rather than left to the seed: the shortest and the
    # longest the definition allows, so every length in between is a new one.
    padre.get("v").set([0.5, -0.5])
    madre.get("v").set([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7])

    longitudes = set()
    for _ in range(300):
        for hijo in padre.crossover(madre):
            longitud = len(hijo["v"])
            assert 2 <= longitud <= 7, f"hijo de longitud {longitud}, fuera de [2, 7]"
            longitudes.add(longitud)

    assert longitudes - {2, 7}, (
        "en 600 hijos no aparece ninguna longitud que no tuvieran los padres: el cruce "
        "no recombina las longitudes"
    )


# --------------------------------------------------------------------------------
# F-36 · get_definition del conector falla con una instancia de estructura
# --------------------------------------------------------------------------------

def test_f36_get_definition_acepta_una_instancia_de_estructura():
    """F-36: es el hermano de F-34, que solo arreglo `get_builtin`. Con una instancia
    de estructura, `get_definition` construye la clave con la clase pelada, que no
    esta en el registro, y responde que el objeto no esta registrado, imprimiendo
    ademas sus valores. La instancia sabe cual de las dos definiciones es la suya."""
    from metagen.framework.domain.core import (DynamicStructureDefinition,
                                               StaticStructureDefinition)

    dominio = Domain()
    dominio.define_static_structure("s", 3)
    dominio.set_structure_to_integer("s", 0, 9)
    dominio.define_dynamic_structure("d", 1, 3)
    dominio.set_structure_to_real("d", 0.0, 1.0)
    set_seed(0)
    solucion = Solution(dominio)
    conector = dominio.get_connector()

    assert conector.get_definition(solucion.get("s")) is StaticStructureDefinition
    assert conector.get_definition(solucion.get("d")) is DynamicStructureDefinition


# --------------------------------------------------------------------------------
# F-37 · El valor de un grupo o de una estructura no es builtin mas alla del primer nivel
# --------------------------------------------------------------------------------

def _solo_builtins(valor) -> bool:
    if isinstance(valor, dict):
        return all(_solo_builtins(v) for v in valor.values())
    if isinstance(valor, list):
        return all(_solo_builtins(v) for v in valor)
    return type(valor) in (int, float, str)


def test_f37_el_valor_de_un_grupo_o_estructura_es_builtin_hasta_el_fondo():
    """F-37: `Solution.__getitem__` promete un `InputValue` y `Structure.get` «el valor
    builtin», pero solo desenvuelven el primer nivel: `solucion["I"]` es un `int`,
    mientras que `solucion["L"]` es un dict de `Integer`, `Real` y `Categorical`, y
    `solucion["SSI"]` una lista de `Integer`. El propio `check` del dominio rechaza
    esos valores, y `json.dumps` no los admite."""
    from conftest import build_full_domain

    dominio = build_full_domain()
    set_seed(0)
    solucion = Solution(dominio)

    for nombre in solucion:
        valor = solucion[nombre]
        assert _solo_builtins(valor), f"{nombre} devuelve {valor!r}"
        assert dominio.get_core().check(nombre, valor), (
            f"el dominio rechaza el valor que su propia solucion devuelve para {nombre}")


# --------------------------------------------------------------------------------
# F-38 · Una estructura acepta cualquier longitud: set, append, insert y del no la comprueban
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre,valor", [
    ("SSI", [1, 2, 3]),                                        # tres elementos, son diez
    ("DSI", [1] * 9),                                          # nueve, el minimo es diez
    ("DSL", [{"EI2": 1, "ER2": 0.5, "EC2": "C1"}] * 5),        # cinco grupos, maximo cuatro
    ("SSL", [{"EI2": 1, "ER2": 0.5, "EC2": "C1"}]),            # un grupo, son dos
    ("SSS", [[0, 9], [1, 2, 3, 4]]),                           # cuatro dentro, maximo tres
    ("SSS", [[0, 9]]),                                         # una interna, son dos
])
def test_f38_set_rechaza_una_lista_de_longitud_invalida(nombre, valor):
    """F-38: `Structure.check` existe y si lanza con una longitud invalida, pero
    `set` no lo llama: cada elemento pasa por `_convert`, que valida su valor, y el
    recuento no lo mira nadie. Una estatica de diez acepta tres; una dinamica de
    diez a cien acepta nueve, o doscientos. Un valor fuera de rango si se rechaza."""
    from conftest import build_full_domain

    dominio = build_full_domain()
    set_seed(0)
    solucion = Solution(dominio)
    antes = len(solucion.get(nombre))

    with pytest.raises(ValueError):
        solucion.set(nombre, valor)
    assert len(solucion.get(nombre)) == antes


def test_f38_crecer_o_encoger_fuera_de_los_limites_se_rechaza():
    """F-38, segunda mitad: `append` deja una dinamica de uno a diez con diecisiete
    elementos, `insert` una estatica de diez con once y `del` con nueve."""
    from conftest import build_full_domain

    dominio = build_full_domain()
    set_seed(0)
    solucion = Solution(dominio)
    dinamica = solucion.get("DSR")          # entre 1 y 10 reales
    estatica = solucion.get("SSI")          # exactamente 10 enteros

    while len(dinamica) < 10:
        dinamica.append(0.5)
    with pytest.raises(ValueError):
        dinamica.append(0.5)
    assert len(dinamica) == 10

    with pytest.raises(ValueError):
        estatica.insert(0, 3)
    with pytest.raises(ValueError):
        del estatica[0]
    assert len(estatica) == 10


# --------------------------------------------------------------------------------
# F-39 · El cruce de una estructura dinamica de grupos comparte los grupos con los padres
# --------------------------------------------------------------------------------

def test_f39_el_cruce_no_comparte_grupos_entre_padres_e_hijos():
    """F-39: en el camino dinamico del cruce, las colas que no se recombinan se copian
    con `copy()`, que es superficial. Para un entero o un real da igual, su valor es
    inmutable; para un grupo, que es una `Solution`, hijo y padre comparten el
    diccionario de variables. Mutar al hijo cambia al padre."""
    from metagen.metaheuristics import GAConnector
    from metagen.metaheuristics.tools import solution_class

    dominio = Domain(connector=GAConnector())
    dominio.define_dynamic_structure("v", 2, 6)
    dominio.define_group("g")
    dominio.define_integer_in_group("g", "i", 0, 100)
    dominio.define_real_in_group("g", "r", 0.0, 1.0)
    dominio.set_structure_to_variable("v", "g")
    clase = solution_class(dominio)

    def valores(solucion):
        return [(g["i"], g["r"]) for g in solucion["v"]]

    for semilla in range(10):
        set_seed(semilla)
        padre, madre = clase(dominio), clase(dominio)
        antes = valores(padre), valores(madre)
        for hijo in padre.crossover(madre):
            for _ in range(5):
                hijo.mutate()
        assert (valores(padre), valores(madre)) == antes, (
            f"semilla {semilla}: mutar a los hijos ha cambiado a los padres")


def test_f39_el_ga_devuelve_un_fitness_que_es_el_de_sus_variables():
    """F-39, la consecuencia: el mejor que registra el GA sigue en la poblacion, sus
    hijos comparten con el sus grupos, y al mutar los hijos cambian sus variables sin
    que su fitness se recalcule. En 2 de 10 semillas el resultado devuelto no vale lo
    que dice. SSGA y el memetico no lo muestran en el mismo dominio."""
    from conftest import build_full_domain, full_domain_fitness
    from metagen.metaheuristics import GA, GAConnector

    dominio = build_full_domain(connector=GAConnector())
    for semilla in range(10):
        mejor = GA(dominio, full_domain_fitness, population_size=4, max_iterations=3, seed=semilla).run()
        assert mejor.get_fitness() == full_domain_fitness(mejor), (
            f"semilla {semilla}: fitness almacenado {mejor.get_fitness()}, real {full_domain_fitness(mejor)}")


# --------------------------------------------------------------------------------
# F-40 · En distribuido, el estado propio del algoritmo se actualiza en una copia y se pierde
# --------------------------------------------------------------------------------

def _esfera_2d():
    dominio = Domain()
    dominio.define_real("x", -5.12, 5.12)
    dominio.define_real("y", -5.12, 5.12)
    return dominio, (lambda s: s["x"] ** 2 + s["y"] ** 2)


def test_f40_tpe_funciona_en_distribuido():
    """F-40: Ray ejecuta `initialize` e `iterate` sobre una copia serializada del
    algoritmo. Lo que esas llamadas guarden en `self` se queda en el worker. TPE guarda
    ahi su historial de soluciones, que es su modelo, asi que en el driver sigue vacio
    y la primera iteracion revienta con `ZeroDivisionError`. Con cualquier warmup.
    Necesita Ray de verdad: se salta donde no este."""
    pytest.importorskip("ray")
    from metagen.metaheuristics import TPE

    dominio, esfera = _esfera_2d()
    mejor = TPE(dominio, esfera, warmup_iterations=2, max_iterations=3, distributed=True, seed=0).run()
    assert mejor.get_fitness() == esfera(mejor)


def test_f40_hill_climbing_conserva_su_lista_tabu_en_distribuido():
    """F-40, la misma perdida sin reventar: `HillClimbing` anade a su lista tabu
    dentro de `iterate`, y en distribuido esa lista acaba con cero entradas donde en
    secuencial acaba con varias. El algoritmo corre, pero sin la memoria que dice
    tener. Necesita Ray de verdad: se salta donde no este."""
    pytest.importorskip("ray")
    from metagen.metaheuristics import HillClimbing

    dominio, esfera = _esfera_2d()
    secuencial = HillClimbing(dominio, esfera, population_size=6, warmup_iterations=1,
                              max_iterations=5, distributed=False, seed=0)
    secuencial.run()
    distribuido = HillClimbing(dominio, esfera, population_size=6, warmup_iterations=1,
                               max_iterations=5, distributed=True, seed=0)
    distribuido.run()

    assert len(secuencial.tabu_list) > 0, "en secuencial la lista tabu tiene que llenarse"
    assert len(distribuido.tabu_list) > 0, "en distribuido la lista tabu se queda vacia"


# --------------------------------------------------------------------------------
# F-41 · check_length de la estructura dinamica ignora el paso de longitud
# --------------------------------------------------------------------------------

def test_f41_check_length_respeta_el_paso_de_longitud():
    """F-41: una dinamica de 2 a 8 con paso 2 declara las longitudes 2, 4, 6 y 8, y
    eso es lo que producen initialize, mutate y el cruce. Pero check_length, la regla
    que set hace cumplir desde F-38, aceptaba cualquier longitud entre el minimo y el
    maximo: quien genera respetaba la rejilla y quien valida no."""
    dominio = Domain()
    dominio.define_dynamic_structure("v", 2, 8, 2)
    dominio.set_structure_to_integer("v", 0, 9)
    definicion = dominio.get_core().get("v")

    assert [n for n in range(11) if definicion.check_length([0] * n)] == [2, 4, 6, 8]

    set_seed(0)
    solucion = Solution(dominio)
    with pytest.raises(ValueError):
        solucion.set("v", [1, 2, 3])
    solucion.set("v", [1, 2, 3, 4])
    assert len(solucion.get("v")) == 4


# --------------------------------------------------------------------------------
# F-29 · CVOA no reproduce entre procesos: itera conjuntos de soluciones
# --------------------------------------------------------------------------------

def test_f29_cvoa_reproduce_entre_procesos():
    """F-29: CVOA recorria `Set[Solution]` para propagar, y el orden de un conjunto
    sigue a los hashes de sus elementos, que Python aleatoriza en cada arranque
    (PEP 456). Misma semilla, distinto PYTHONHASHSEED, distinta pandemia. Como en F-26,
    se cruza la frontera del proceso a proposito y se fijan dos hash seeds concretos.
    Una cepa: con varias el entrelazado de hilos sigue sin fijarse (A-06)."""
    programa = """
from metagen.framework import Domain
from metagen.metaheuristics import cvoa_launcher
from metagen.metaheuristics.cvoa.common_tools import StrainProperties
dominio = Domain()
dominio.define_real("x", -5.0, 5.0)
dominio.define_real("y", -5.0, 5.0)
mejor = cvoa_launcher([StrainProperties("S1", pandemic_duration=4, social_distancing=2)],
                      dominio, lambda s: s["x"] ** 2 + s["y"] ** 2, seed=0)
print(repr(mejor.get_fitness()))
"""
    resultados = []
    for hash_seed in ("0", "1"):
        entorno = {**os.environ, "PYTHONHASHSEED": hash_seed}
        salida = subprocess.run([sys.executable, "-c", programa], env=entorno,
                                capture_output=True, text=True, check=True)
        resultados.append(salida.stdout.strip().splitlines()[-1])
    assert resultados[0] == resultados[1], (
        f"la misma semilla da pandemias distintas segun PYTHONHASHSEED: {resultados}")


# --------------------------------------------------------------------------------
# F-27 · p_isolation significa lo contrario de lo que dice su nombre
# --------------------------------------------------------------------------------

def _cepa_con(p_isolation: float):
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties
    from metagen.metaheuristics.cvoa.cvoa import CVOA
    from metagen.metaheuristics.cvoa.local_state import LocalPandemicState

    set_seed(0)
    dominio, fitness = _dominio_y_fitness_de_prueba()
    propiedades = StrainProperties("S1", pandemic_duration=4, social_distancing=1,
                                   p_isolation=p_isolation)
    cepa = CVOA(LocalPandemicState(Solution(dominio)), dominio, fitness, propiedades)
    cepa.run()
    return cepa


def test_f27_aislar_con_certeza_deja_solo_al_mejor():
    """F-27: `random() < p_isolation` contagiaba y la rama contraria aislaba, asi que el
    parametro era la probabilidad de NO aislarse y mas aislamiento daba mas contagios.
    Con p_isolation = 1 y distanciamiento desde la primera iteracion, nadie nuevo puede
    entrar en la poblacion: solo queda el mejor de la cepa, que se conserva aparte. Con
    el codigo anterior esa misma configuracion hacia explotar la pandemia."""
    assert len(_cepa_con(1.0).infected) == 1


def test_f27_sin_aislamiento_la_pandemia_crece():
    """La otra punta: con p_isolation = 0 todo contagio entra, igual que antes del
    distanciamiento."""
    assert len(_cepa_con(0.0).infected) > 1


# --------------------------------------------------------------------------------
# F-28 · Tres parametros por defecto de CVOA no son los que sugiere el articulo
# --------------------------------------------------------------------------------

def test_f28_los_valores_por_defecto_son_los_del_articulo():
    """F-28: la ventaja n.1 que vende el articulo es que los parametros vienen fijados
    por la epidemiologia, en su seccion "Suggested parameters setup". Siete de los diez
    coincidian; pandemic_duration (10), p_isolation (0.5) y p_re_infection (0.001) no,
    y con 10 iteraciones y distanciamiento desde la 7 la pandemia nunca llegaba a la
    fase en que se apaga."""
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties

    articulo = dict(pandemic_duration=30, spreading_rate=5, min_superspreading_rate=6,
                    max_superspreading_rate=15, social_distancing=7, p_isolation=0.7,
                    p_travel=0.1, p_re_infection=0.02, p_superspreader=0.1, p_die=0.05)
    defecto = StrainProperties()._asdict()
    assert {k: defecto[k] for k in articulo} == articulo


# --------------------------------------------------------------------------------
# F-42 · El CVOA distribuido revienta con update_isolated=True: ray.remote envuelve una llamada
# --------------------------------------------------------------------------------

def test_f42_el_cvoa_distribuido_admite_update_isolated():
    """F-42: la rama del aislamiento del gemelo distribuido, en dos sitios, hacia
    `ray.remote(estado.isolate_individual_conditional_state.remote(...))`. ray.remote es
    un decorador, y recibir el ObjectRef de una llamada lo hace reventar con
    AssertionError en cuanto llega el distanciamiento. `update_isolated=True` es el
    ejemplo publicado en la documentacion del CVOA distribuido. Necesita Ray de
    verdad: se salta donde no este."""
    pytest.importorskip("ray")
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties
    from metagen.metaheuristics.cvoa.distributed_launcher import distributed_cvoa_launcher

    dominio, fitness = _dominio_y_fitness_de_prueba()
    mejor = distributed_cvoa_launcher(
        [StrainProperties("S1", pandemic_duration=3, social_distancing=1)],
        dominio, fitness, update_isolated=True, seed=0)
    assert mejor.get_fitness() == fitness(mejor)


# --------------------------------------------------------------------------------
# F-43 · El reparto distribuido lee las CPU disponibles, que van con retraso: todo a un worker
# --------------------------------------------------------------------------------

def test_f43_el_reparto_usa_las_cpu_del_cluster_no_las_libres_en_ese_instante():
    """F-43: `assign_load_equally` decidia en cuantos trozos partir el trabajo leyendo
    `ray.available_resources()`, que es una instantanea: las CPU libres en ese momento,
    con retraso, y sin la clave cuando estan todas ocupadas. Desde la segunda iteracion
    de cualquier algoritmo distribuido devolvia un solo trozo, y todo el trabajo iba a
    un worker. Aqui se ocupa una CPU con una tarea larga: el reparto tiene que seguir
    siendo en tantos trozos como CPU tiene el cluster, que no han cambiado. La
    expectativa se calcula con las CPU del cluster que haya, no con un numero fijo:
    otro test puede haber dejado Ray arrancado con las de la maquina. Necesita Ray de
    verdad: se salta donde no este."""
    import time
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics.distributed_tools import assign_load_equally

    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=2, include_dashboard=False, ignore_reinit_error=True)
    try:
        cpus = int(ray.cluster_resources()["CPU"])
        assert cpus >= 2, "con una sola CPU no hay reparto que comprobar"

        @ray.remote
        def ocupa_una_cpu():
            time.sleep(3)

        en_marcha = ocupa_una_cpu.remote()
        time.sleep(0.5)
        assert assign_load_equally(6 * cpus) == [6] * cpus, (
            "con una CPU ocupada el reparto deja de ser en un trozo por CPU del cluster")
        ray.get(en_marcha)
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


# --------------------------------------------------------------------------------
# F-44 · El Ray que arranca MetaGen se queda vivo si el bucle lanza, y el lanzador de CVOA no lo apaga nunca
# --------------------------------------------------------------------------------

def _con_ray_apagado(ray):
    """Los tests de esta suite dejan Ray como lo encontraron; si alguno lo dejo
    arrancado, aqui se apaga para que «lo arranco MetaGen» tenga sentido."""
    if ray.is_initialized():
        ray.shutdown()


def test_f44_run_apaga_el_ray_que_arranco_aunque_el_bucle_lance():
    """F-44: el `ray.shutdown()` de run() estaba en la ruta normal, no en un
    `finally`, asi que si el fitness o el bucle lanzaban, el runtime que run() habia
    arrancado seguia vivo, con sus workers, hasta que muriera el interprete. Es la
    mitad simetrica de F-21. Necesita Ray de verdad: se salta donde no este."""
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics import RandomSearch

    dominio, _ = _dominio_y_fitness_de_prueba()

    def revienta(solucion):
        raise RuntimeError("fitness que revienta")

    _con_ray_apagado(ray)
    try:
        with pytest.raises(Exception):
            RandomSearch(dominio, revienta, population_size=2, max_iterations=1,
                         distributed=True, seed=7).run()
        assert not ray.is_initialized(), (
            "run() arranco Ray, el bucle lanzo y el runtime se ha quedado vivo")
    finally:
        _con_ray_apagado(ray)


def test_f44_el_lanzador_distribuido_de_cvoa_apaga_el_ray_que_arranco():
    """F-44: `distributed_cvoa_launcher` hacia `ray.init()` si Ray no estaba
    arrancado y no lo apagaba nunca: el runtime, su actor y sus workers seguian vivos
    para el resto del proceso, y lo siguiente que distribuyera en ese proceso se
    encontraba un Ray que no habia pedido. Necesita Ray de verdad."""
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties
    from metagen.metaheuristics.cvoa.distributed_launcher import distributed_cvoa_launcher

    dominio, fitness = _dominio_y_fitness_de_prueba()
    _con_ray_apagado(ray)
    try:
        distributed_cvoa_launcher([StrainProperties("S1", pandemic_duration=2)],
                                  dominio, fitness, seed=0)
        assert not ray.is_initialized(), (
            "el lanzador arranco Ray y lo ha dejado arrancado al terminar")
    finally:
        _con_ray_apagado(ray)


def test_f44_el_lanzador_distribuido_de_cvoa_no_apaga_un_ray_que_no_arranco():
    """F-44, la otra cara: el lanzador solo debe apagar el Ray que arranco el, igual
    que run() desde F-21. Con un runtime que ya estaba, lo deja como estaba."""
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties
    from metagen.metaheuristics.cvoa.distributed_launcher import distributed_cvoa_launcher

    dominio, fitness = _dominio_y_fitness_de_prueba()
    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=2, include_dashboard=False, ignore_reinit_error=True)
    try:
        distributed_cvoa_launcher([StrainProperties("S1", pandemic_duration=2)],
                                  dominio, fitness, seed=0)
        assert ray.is_initialized(), "el lanzador ha apagado un Ray que no arranco el"
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


# --------------------------------------------------------------------------------
# A-06, residuo · Los workers de Ray arrancaban con su propio estado: nada distribuido reproducia
# --------------------------------------------------------------------------------

def _ejecucion_distribuida(nombre: str, semilla: int):
    """Lanza un algoritmo en distribuido y devuelve lo que tiene que repetirse: el
    fitness del mejor y el historial entero, valor a valor."""
    from metagen.metaheuristics import RandomSearch, GA, Memetic, TPE, GAConnector

    dominio, esfera = _esfera_2d()
    dominio_ga = Domain(connector=GAConnector())
    dominio_ga.define_real("x", -5.0, 5.0)
    dominio_ga.define_real("y", -5.0, 5.0)
    fabricas = {
        "RandomSearch": lambda: RandomSearch(dominio, esfera, population_size=6, max_iterations=3,
                                             distributed=True, seed=semilla),
        "GA": lambda: GA(dominio_ga, esfera, population_size=6, max_iterations=3,
                         distributed=True, seed=semilla),
        # distribution_level=2 cubre las dos busquedas locales distribuidas del memetico
        "Memetic": lambda: Memetic(dominio_ga, esfera, population_size=6, max_iterations=2,
                                   neighbor_population_size=4, distributed=True,
                                   distribution_level=2, seed=semilla),
        # TPE tira del generador de NumPy; su warmup cubre la exploracion aleatoria distribuida
        "TPE": lambda: TPE(dominio, esfera, warmup_iterations=2, max_iterations=3,
                           distributed=True, seed=semilla),
    }
    algoritmo = fabricas[nombre]()
    mejor = algoritmo.run()
    return mejor.get_fitness(), list(algoritmo.best_solution_fitnesses)


@pytest.mark.parametrize("nombre", ["RandomSearch", "GA", "Memetic", "TPE"])
def test_a06_la_misma_semilla_reproduce_en_distribuido(nombre):
    """A-06 dejo dicho que los workers de Ray arrancaban cada uno con su propio
    estado de generador, asi que `seed` no reproducia ninguna ejecucion distribuida:
    dos lanzamientos identicos daban resultados distintos. Ahora cada tarea de Ray
    recibe una semilla derivada del generador del driver y siembra los suyos antes de
    trabajar. Necesita Ray de verdad: se salta donde no este."""
    ray = pytest.importorskip("ray")
    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=2, include_dashboard=False, ignore_reinit_error=True)
    try:
        primera = _ejecucion_distribuida(nombre, 3)
        segunda = _ejecucion_distribuida(nombre, 3)
        assert primera == segunda, (
            f"{nombre} distribuido con la misma semilla dio {primera} y luego {segunda}")
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


def test_a06_la_misma_semilla_reproduce_una_cepa_de_cvoa_distribuida():
    """A-06, residuo, en el CVOA distribuido: la cepa corre en su propio proceso y
    sortea alli, asi que la semilla del lanzador no le llegaba. Con una sola cepa no
    hay entrelazado con otras y la pandemia tiene que repetirse. Necesita Ray."""
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties
    from metagen.metaheuristics.cvoa.distributed_launcher import distributed_cvoa_launcher

    dominio, fitness = _dominio_y_fitness_de_prueba()
    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=2, include_dashboard=False, ignore_reinit_error=True)
    try:
        resultados = [distributed_cvoa_launcher([StrainProperties("S1", pandemic_duration=3)],
                                                dominio, fitness, seed=5).get_fitness()
                      for _ in range(2)]
        assert resultados[0] == resultados[1], f"la misma semilla dio {resultados}"
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


# --------------------------------------------------------------------------------
# F-45 · El conjunto de aislados esta inerte; el aislado no bloquea el punto, a proposito
# --------------------------------------------------------------------------------

def _portador_y_cepa_local(update_isolated: bool):
    """Una cepa de hilos ya en fase de distanciamiento, con aislamiento seguro, y un
    portador evaluado para contagiar desde el."""
    from metagen.metaheuristics.cvoa.common_tools import StrainProperties
    from metagen.metaheuristics.cvoa.cvoa import CVOA
    from metagen.metaheuristics.cvoa.local_state import LocalPandemicState

    set_seed(0)
    dominio, fitness = _dominio_y_fitness_de_prueba()
    propiedades = StrainProperties("S1", pandemic_duration=3, social_distancing=1, p_isolation=1.0)
    estado = LocalPandemicState(Solution(dominio))
    cepa = CVOA(estado, dominio, fitness, propiedades, update_isolated=update_isolated)
    cepa.time = 1
    portador = Solution(dominio)
    portador.evaluate(fitness)
    return cepa, estado, portador


@pytest.mark.parametrize("update_isolated", [False, True])
def test_f45_el_aislado_se_cuenta_y_no_bloquea_el_punto(update_isolated):
    """F-45: el conjunto de aislados exigia un estado que ningun individuo puede tener,
    asi que no registro nunca a nadie, y update_isolated no hacia nada. Con
    p_isolation = 1 y distanciamiento activo, los cinco contagios de un portador se
    aislan: ninguno entra en la poblacion y los cinco se cuentan, pida lo que pida
    update_isolated. Y NO pasan a recuperados: MetaGen se aparta ahi del articulo a
    proposito, medido, para que el punto siga abierto; la semantica del articulo ira
    en ProbabilisticCVOA."""
    cepa, estado, portador = _portador_y_cepa_local(update_isolated)

    nuevos = type(cepa).infect_individuals_from(cepa.global_state, cepa.fitness_function, cepa.strain_properties,
                                                portador, 1, 5, cepa.time)

    assert len(nuevos) == 0, "con p_isolation = 1 nadie entra en la poblacion"
    assert estado.get_pandemic_report()["isolated"] == 5, "el informe no cuenta a los aislados"
    assert estado.get_recovered_len() == 0, "el aislado no debe bloquear el punto en CVOA"


def test_f45_el_aislado_se_cuenta_en_distribuido():
    """F-45 en las otras dos copias del contagio: el metodo del gemelo distribuido y la
    funcion de `distributed_tools` que ejecutan las tareas de Ray. Necesita Ray de
    verdad: se salta donde no este."""
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics.cvoa.common_tools import SolutionSet, StrainProperties
    from metagen.metaheuristics.cvoa.distributed_cvoa import DistributedCVOA
    from metagen.metaheuristics.cvoa.ray_tools import (RemotePandemicState, RemotePandemicStateProxy,
                                                                spread_on_ray)

    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=2, include_dashboard=False, ignore_reinit_error=True)
    try:
        set_seed(0)
        dominio, fitness = _dominio_y_fitness_de_prueba()
        propiedades = StrainProperties("S1", pandemic_duration=3, social_distancing=1, p_isolation=1.0)
        portador = Solution(dominio)
        portador.evaluate(fitness)

        estado = RemotePandemicState.remote(Solution(dominio))
        cepa = DistributedCVOA(estado, dominio, fitness, propiedades)
        cepa.time = 1
        nuevos = type(cepa).infect_individuals_from(cepa.global_state, cepa.fitness_function, cepa.strain_properties,
                                                    portador, 1, 5, cepa.time)
        assert len(nuevos) == 0
        # La cepa envia al actor lo que ha escrito antes de la siguiente lectura y al terminar (E-09).
        cepa.global_state.flush()
        assert ray.get(estado.get_pandemic_report.remote())["isolated"] == 5, (
            "el metodo del gemelo distribuido no cuenta a los aislados")
        assert ray.get(estado.get_recovered_len.remote()) == 0

        # The Ray task path: one task per carrier. As a superspreader the carrier
        # infects at least six, so the isolated count cannot be zero by chance.
        estado = RemotePandemicStateProxy(RemotePandemicState.remote(Solution(dominio)))
        nuevos = spread_on_ray(DistributedCVOA, estado, dominio, fitness, propiedades,
                               SolutionSet([portador]), SolutionSet([portador]), 1)
        assert len(nuevos) == 0
        assert estado.get_pandemic_report()["isolated"] >= 6, (
            "la tarea de contagio de Ray no cuenta a los aislados")
        assert estado.get_recovered_len() == 0
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


# --------------------------------------------------------------------------------
# F-46 · En distribuido, una poblacion menor que el numero de CPU deja islas de un individuo
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre", ["GA", "Memetic"])
def test_f46_una_poblacion_menor_que_las_cpu_no_deja_islas_de_un_individuo(nombre):
    """F-46: assign_load_equally parte la poblacion en una isla por CPU sin mirar
    cuantos individuos caben en cada una. Con dos CPU y tres individuos, una isla se
    queda con uno solo, y el GA y el memetico, que necesitan dos para su elite,
    revientan con IndexError. En secuencial la misma configuracion funciona. Necesita
    Ray de verdad: se salta donde no este."""
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics import GA, Memetic, GAConnector

    dominio = Domain(connector=GAConnector())
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_real("y", -5.0, 5.0)
    esfera = lambda s: s["x"] ** 2 + s["y"] ** 2
    fabricas = {
        "GA": lambda: GA(dominio, esfera, population_size=3, max_iterations=2, distributed=True, seed=0),
        "Memetic": lambda: Memetic(dominio, esfera, population_size=3, max_iterations=2,
                                   neighbor_population_size=2, distributed=True, seed=0),
    }
    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=2, include_dashboard=False, ignore_reinit_error=True)
    try:
        mejor = fabricas[nombre]().run()
        assert mejor.get_fitness() == esfera(mejor)
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


def test_f46_el_reparto_respeta_el_tamano_minimo_de_isla():
    """F-46, el mecanismo: con un minimo de dos por isla, tres individuos en dos CPU van
    en una sola isla y cuatro en dos de dos; sin minimo, como antes, una isla por CPU."""
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics.distributed_tools import assign_load_equally

    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=2, include_dashboard=False, ignore_reinit_error=True)
    try:
        assert assign_load_equally(3) == [2, 1]
        assert assign_load_equally(3, minimum_chunk=2) == [3]
        assert assign_load_equally(4, minimum_chunk=2) == [2, 2]
        assert assign_load_equally(1, minimum_chunk=2) == [1], "una poblacion menor que el minimo va entera a una isla"
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


# --------------------------------------------------------------------------------
# F-47 · TPE cuesta 220 evaluaciones antes de su primera iteracion, y el usuario no lo ve ni lo controla
# --------------------------------------------------------------------------------

def test_f47_tpe_expone_la_poblacion_y_su_coste_es_el_que_dice():
    """F-47: TPE heredaba una poblacion de 20 que no exponia, y con 10 rondas de warmup
    hacia 220 evaluaciones antes de iterar: una peticion de 100 evaluaciones recibia
    320 sin que ninguna docstring lo dijera. Ahora `population_size` es un parametro
    y la docstring da la formula: population * (warmup + 1) + pool * iteraciones."""
    from metagen.metaheuristics import TPE

    dominio, esfera = _esfera_2d()
    llamadas = []
    contada = lambda s: llamadas.append(1) or esfera(s)

    TPE(dominio, contada, population_size=4, warmup_iterations=1, candidate_pool_size=2,
        max_iterations=3, seed=0).run()
    assert len(llamadas) == 4 * (1 + 1) + 2 * 3, "el coste de TPE no es el que documenta"

    llamadas.clear()
    TPE(dominio, contada, warmup_iterations=0, candidate_pool_size=2, max_iterations=1, seed=0).run()
    assert len(llamadas) == 20 + 2, "sin warmup, TPE cuesta su poblacion mas el pool por iteracion"


# --------------------------------------------------------------------------------
# F-54 · HillClimbing con gamma_config toma la parte de la poblacion anterior, no de population_size
# --------------------------------------------------------------------------------

def test_f54_el_vecindario_de_gamma_es_una_parte_de_la_poblacion():
    """F-54: con un gamma_config, cada iteracion evalua la parte de la poblacion que da el
    esquema. La poblacion que recibe `iterate` es el vecindario de la iteracion anterior,
    asi que la parte se tomaba de algo que ya se habia reducido: con poblacion 10 y gamma
    de 0.8 a 0.5, 8, 6, 4, 3, 2, 1, 1, 1 vecinos en vez de 8, 8, 7, 7, 6, 6, 6, 5."""
    from metagen.metaheuristics import HillClimbing
    from metagen.metaheuristics.gamma_schedules import GammaConfig, compute_gamma

    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_real("y", -5.0, 5.0)
    esquema = GammaConfig(gamma_function="linear", minimum=0.5, maximum=0.8)
    algoritmo = HillClimbing(dominio, lambda s: s["x"] ** 2 + s["y"] ** 2, population_size=10,
                             warmup_iterations=0, max_iterations=8, seed=0, gamma_config=esquema)
    algoritmo.run()
    evaluaciones = [10] + [registro["evaluations"] for registro in algoritmo.history]
    vecinos = [despues - antes for antes, despues in zip(evaluaciones, evaluaciones[1:])]
    esperados = [max(1, round(compute_gamma(esquema, iteration=i, max_iterations=8, num_solutions=10) * 10))
                 for i in range(8)]
    assert vecinos == esperados


# --------------------------------------------------------------------------------
# F-53 · El warmup de TPE y KernelTPE no llega al modelo: de sus evaluaciones solo queda la mejor
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre", ["KernelTPE"])
def test_f53_las_evaluaciones_del_warmup_llegan_al_modelo_de_tpe(nombre):
    """F-53: TPE modela sobre su poblacion, que es su historial (F-40). El warmup evalua
    `population_size` soluciones por ronda, pero de cada ronda solo guarda la mejor, y
    `_initialize` sustituye despues la poblacion por la suya: la primera iteracion modela
    sobre las soluciones de la inicializacion y ninguna del warmup. Con 8 de poblacion y
    3 rondas, 24 evaluaciones que no informan al modelo. Se arregla en KernelTPE, que no
    recorta su historial; TPE se queda como esta, que es el del articulo publicado y donde
    el cambio no ganaba nada (medido: 234 de 330 antes y despues)."""
    import metagen.metaheuristics as mh

    dominio, esfera = _esfera_2d()
    evaluadas = []
    contada = lambda s: evaluadas.append((s["x"], s["y"])) or esfera(s)
    vistas = []

    class Espia(getattr(mh, nombre)):
        def iterate(self, solutions):
            if not vistas:
                vistas.extend((s["x"], s["y"]) for s in solutions)
            return super().iterate(solutions)

    extra = {"candidate_pool_size": 2} if nombre == "TPE" else {}
    Espia(dominio, contada, population_size=8, warmup_iterations=3, max_iterations=1, seed=0, **extra).run()
    del_warmup = evaluadas[:8 * 3]
    assert len(del_warmup) == 24
    assert set(del_warmup) <= set(vistas), (
        f"el modelo ve {len(set(del_warmup) & set(vistas))} de las 24 evaluaciones del warmup")


def test_f53_tpe_conserva_su_warmup_como_estaba():
    """F-53, la otra mitad: TPE, el del articulo publicado, sigue pasando solo el mejor del
    warmup."""
    from metagen.metaheuristics import KernelTPE, TPE

    assert TPE.keeps_warmup is False and KernelTPE.keeps_warmup is True


# --------------------------------------------------------------------------------
# F-56 · Una estructura dinamica que cambia de longitud saca las extremas la mitad de veces
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("minimo, maximo, paso", [(1, 3, None), (2, 8, 2)])
def test_f56_cambiar_de_longitud_saca_todas_las_longitudes_por_igual(minimo, maximo, paso):
    """F-56: `Structure._resize` sorteaba la longitud nueva redondeando un real uniforme,
    asi que la minima y la maxima salian la mitad de veces que cada intermedia (con 1-3,
    25 %, 50 %, 25 %), mientras que al crear la estructura salen todas por igual. Al
    cambiar de longitud tiene que sortearlas como al crearla."""
    dominio = Domain()
    dominio.define_dynamic_structure("capas", minimo, maximo, paso)
    dominio.define_integer("ancho", 1, 10)
    dominio.set_structure_to_variable("capas", "ancho")

    set_seed(5)
    longitudes = list(range(minimo, maximo + 1, paso or 1))
    cuenta = dict.fromkeys(longitudes, 0)
    veces = 6000
    for _ in range(veces):
        capas = Solution(dominio, connector=dominio.get_connector()).get("capas")
        capas._resize()
        cuenta[len(capas)] += 1
    esperada = veces / len(longitudes)
    for longitud, vistas in cuenta.items():
        assert abs(vistas - esperada) < 0.1 * esperada, f"longitud {longitud}: {vistas} de {veces}, {cuenta}"


# --------------------------------------------------------------------------------
# F-57 · CVOA evalua a aislados, rechazados y la ultima generacion, y su valor no compite por el mejor
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre", ["CVOA", "ProbabilisticCVOA"])
def test_f57_cvoa_devuelve_lo_mejor_que_evaluo(nombre):
    """F-57: `infect` evaluaba al contagiado en el momento del contagio y el mejor solo se
    actualizaba con los que entraban en la poblacion de la iteracion siguiente: los
    aislados, los rechazados y la ultima generacion gastaban evaluaciones cuyo valor nunca
    competia, y CVOA devolvia algo peor que lo mejor que habia evaluado. Ahora solo se
    evalua a quien entra en la poblacion, y todo lo evaluado compite por el mejor."""
    from metagen.metaheuristics import ProbabilisticCVOA, StrainProperties, cvoa_launcher
    from metagen.metaheuristics.cvoa.cvoa import CVOA

    clase = {"CVOA": CVOA, "ProbabilisticCVOA": ProbabilisticCVOA}[nombre]
    for semilla in range(6):
        dominio = Domain()
        dominio.define_real("x", -5.0, 5.0)
        dominio.define_real("y", -5.0, 5.0)
        valores = []

        def esfera(solucion):
            valor = solucion["x"] ** 2 + solucion["y"] ** 2
            valores.append(valor)
            return valor

        mejor = cvoa_launcher([StrainProperties("S1", pandemic_duration=6, social_distancing=2)], dominio, esfera,
                              seed=semilla, strain_class=clase)
        assert mejor.get_fitness() == min(valores), (
            f"semilla {semilla}: devuelve {mejor.get_fitness()} y evaluo {min(valores)}")


# --------------------------------------------------------------------------------
# F-58 · Un real con paso saca los extremos de su rejilla la mitad de veces
# --------------------------------------------------------------------------------

def _frecuencias(valores):
    cuenta = {}
    for valor in valores:
        cuenta[round(valor, 9)] = cuenta.get(round(valor, 9), 0) + 1
    return cuenta


def test_f58_un_real_con_paso_saca_todos_los_puntos_de_su_rejilla_por_igual():
    """F-58: `Real.initialize` y `Real.mutate` llevaban un real uniforme al punto de la
    rejilla mas cercano, asi que cada extremo del intervalo recibia medio intervalo: en
    [0, 1] de 0,25 en 0,25, 12,5 % en cada extremo frente al 20 %. Al crear, al mutar sin
    limite y al mutar dentro de una ventana, todos los puntos de la rejilla del intervalo
    tienen que salir por igual, y siempre en la rejilla del dominio."""
    from metagen.framework.solution.types.real import Real
    from metagen.framework.domain import RealDefinition

    set_seed(9)
    definicion = RealDefinition(0.0, 1.0, 0.25)
    veces = 8000

    def por_igual(cuenta, puntos):
        assert sorted(cuenta) == puntos, cuenta
        esperada = veces / len(puntos)
        for punto, vistas in cuenta.items():
            assert abs(vistas - esperada) < 0.1 * esperada, f"{punto}: {vistas} de {veces}, {cuenta}"

    creados = []
    for _ in range(veces):
        real = Real(definicion)
        creados.append(real.get())
    por_igual(_frecuencias(creados), [0.0, 0.25, 0.5, 0.75, 1.0])

    real, mutados = Real(definicion), []
    for _ in range(veces):
        real.mutate()
        mutados.append(real.get())
    por_igual(_frecuencias(mutados), [0.0, 0.25, 0.5, 0.75, 1.0])

    en_ventana = []
    for _ in range(veces):
        real = Real(definicion)
        real.set(0.5)
        real.mutate(alteration_limit=0.3)
        en_ventana.append(real.get())
    por_igual(_frecuencias(en_ventana), [0.25, 0.5, 0.75])


# --------------------------------------------------------------------------------
# F-59 · Un fitness NaN se queda como mejor solucion
# --------------------------------------------------------------------------------

def _f59_algoritmo(nombre, dominio, fitness):
    from metagen.metaheuristics import (GA, SA, SSGA, TPE, GAConnector, HillClimbing, KernelTPE, Memetic,
                                        RandomSearch, TabuSearch)

    if nombre in ("GA", "SSGA", "Memetic"):
        conectado = Domain(GAConnector())
        conectado.define_real("x", -5.0, 5.0)
        dominio = conectado
    comunes = {"seed": 3, "max_iterations": 6}
    if nombre == "RandomSearch":
        return RandomSearch(dominio, fitness, population_size=6, **comunes)
    if nombre == "SA":
        return SA(dominio, fitness, **comunes)
    if nombre == "HillClimbing":
        return HillClimbing(dominio, fitness, population_size=6, **comunes)
    if nombre == "TabuSearch":
        return TabuSearch(dominio, fitness, population_size=6, **comunes)
    if nombre == "GA":
        return GA(dominio, fitness, population_size=6, **comunes)
    if nombre == "SSGA":
        return SSGA(dominio, fitness, population_size=6, **comunes)
    if nombre == "TPE":
        return TPE(dominio, fitness, warmup_iterations=2, **comunes)
    if nombre == "KernelTPE":
        return KernelTPE(dominio, fitness, warmup_iterations=2, seed=3, max_iterations=20)
    return Memetic(dominio, fitness, population_size=6, neighbor_population_size=2, **comunes)


@pytest.mark.parametrize("nombre", ["RandomSearch", "SA", "HillClimbing", "TabuSearch", "GA", "SSGA", "TPE",
                                    "KernelTPE", "Memetic"])
def test_f59_un_fitness_nan_no_se_queda_como_el_mejor(nombre):
    """F-59: `nan < x` y `x < nan` son siempre falsos, asi que una evaluacion que devolvia
    NaN y llegaba a ser la mejor ya no la desbancaba nada: la ejecucion entera devolvia NaN.
    Un NaN cuenta como el peor valor posible, y el resultado es lo mejor que se evaluo."""
    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)
    valores = []

    def fitness(solucion):
        valor = math.nan if not valores else (solucion["x"] - 1.0) ** 2
        valores.append(valor)
        return valor

    mejor = _f59_algoritmo(nombre, dominio, fitness).run()
    assert not math.isnan(mejor.get_fitness())
    assert mejor.get_fitness() == min(v for v in valores if not math.isnan(v))


def test_f59_un_modelo_con_fitness_nan_no_se_queda_como_el_mejor_modelo():
    """F-59, el mismo fallo en el mejor modelo: un primer par (NaN, modelo) se quedaba como
    `best_model` y ningun valor posterior lo sustituia."""
    from metagen.metaheuristics import RandomSearch

    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)
    valores = []

    def fitness(solucion):
        valor = math.nan if not valores else (solucion["x"] - 1.0) ** 2
        valores.append(valor)
        return valor, f"modelo {len(valores)}"

    algoritmo = RandomSearch(dominio, fitness, population_size=6, max_iterations=4, seed=3)
    algoritmo.run()
    reales = [v for v in valores if not math.isnan(v)]
    assert algoritmo.best_model == f"modelo {valores.index(min(reales)) + 1}"


# --------------------------------------------------------------------------------
# F-60 · Un real con paso mayor que el limite de alteracion no muta nunca
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("limite", ["relativo", 0.1])
@pytest.mark.parametrize("desde, vecinos", [(0.5, [0.25, 0.5, 0.75]), (0.0, [0.0, 0.25]), (1.0, [0.75, 1.0])])
def test_f60_un_real_con_paso_mayor_que_el_limite_se_mueve_un_paso(limite, desde, vecinos):
    """F-60: con un limite de alteracion menor que el paso, la ventana [v - L, v + L] solo
    contenia el valor actual, asi que un real con paso no se movia nunca: con
    RelativeAlteration(0.2), el vecindario por defecto de HillClimbing, TabuSearch, SA,
    Memetic y la mutacion de GA y SSGA, en [0, 1] de 0,25 en 0,25. Es el gemelo en Real
    de F-50. La ventana alcanza al menos un paso, y sigue en la rejilla y en el dominio."""
    from metagen.framework import RelativeAlteration

    dominio = Domain()
    dominio.define_real("x", 0.0, 1.0, 0.25)
    alteracion = RelativeAlteration(0.2) if limite == "relativo" else limite
    set_seed(4)
    solucion = Solution(dominio)
    solucion["x"] = desde
    alcanzados = set()
    for _ in range(600):
        copia = copy.deepcopy(solucion)
        copia.get("x").mutate(alteration_limit=alteracion)
        alcanzados.add(round(copia["x"], 9))
    assert sorted(alcanzados) == vecinos


# --------------------------------------------------------------------------------
# F-61 · KernelTPE revienta con un entero cuyo paso no divide el rango
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("tipo, minimo, maximo, paso, rejilla", [
    ("entero", 0, 11, 4, {0, 4, 8}),
    ("real", 0.0, 1.0, 0.375, {0.0, 0.375, 0.75}),
])
def test_f61_kernel_tpe_propone_solo_puntos_de_la_rejilla(tipo, minimo, maximo, paso, rejilla):
    """F-61: `_snap` llevaba el valor al punto de la rejilla mas cercano sin acotar el indice:
    con (0, 11, 4), 10,7 iba a 12 y se recortaba a 11, fuera de la rejilla; en un entero, el
    recorte contra un maximo float lo dejaba en 11.0 y el dominio lo rechazaba con ValueError.
    Con un real (0, 1, 0,375) el 1,0 salia fuera de la rejilla en silencio. Todo lo evaluado
    tiene que ser un punto de la rejilla, y un entero, un int."""
    from metagen.metaheuristics import KernelTPE

    dominio = Domain()
    if tipo == "entero":
        dominio.define_integer("v", minimo, maximo, paso)
    else:
        dominio.define_real("v", minimo, maximo, paso)
    vistos = []

    def fitness(solucion):
        vistos.append(solucion["v"])
        return -float(solucion["v"])

    KernelTPE(dominio, fitness, max_iterations=120, warmup_iterations=5, seed=0).run()
    assert {round(v, 9) for v in vistos} <= rejilla
    if tipo == "entero":
        assert all(type(v) is int for v in vistos)


# --------------------------------------------------------------------------------
# F-62 · TPE ignora el paso de los enteros y los reales
# --------------------------------------------------------------------------------

def test_f62_tpe_evalua_y_devuelve_solo_puntos_de_la_rejilla():
    """F-62: `TPEReal.resample` y `TPEInteger.resample` dejaban el valor dibujado del modelo
    tal cual (el entero, solo redondeado a la unidad), asi que con paso TPE evaluaba y
    devolvia puntos que no eran del dominio: 322 de 480 reales fuera de la rejilla y un
    mejor con x = 0,3255 de paso 0,25. Todo lo evaluado tiene que estar en la rejilla."""
    from metagen.metaheuristics import TPE

    dominio = Domain()
    dominio.define_real("x", 0.0, 1.0, 0.25)
    dominio.define_integer("n", 0, 22, 5)
    vistos = []

    def fitness(solucion):
        vistos.append((solucion["x"], solucion["n"]))
        return (solucion["x"] - 0.33) ** 2 + (solucion["n"] - 7) ** 2

    mejor = TPE(dominio, fitness, max_iterations=15, warmup_iterations=5, seed=0).run()
    assert {round(x, 9) for x, _ in vistos} <= {0.0, 0.25, 0.5, 0.75, 1.0}
    assert {n for _, n in vistos} <= {0, 5, 10, 15, 20}
    assert (mejor["x"], mejor["n"]) == (0.25, 5)


# --------------------------------------------------------------------------------
# F-63 · Un segundo run() sobre el mismo objeto arrastra el estado del primero
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre", ["RandomSearch", "SA", "HillClimbing", "TabuSearch", "GA", "SSGA", "TPE",
                                    "KernelTPE", "Memetic"])
def test_f63_un_segundo_run_es_una_ejecucion_nueva(nombre):
    """F-63: `run()` reiniciaba el historial y los contadores, pero no el mejor, la
    poblacion, la iteracion ni la curva de mejores, y `HillClimbing` no vaciaba su lista
    tabu: el mismo objeto con otra semilla devolvia el mejor de la ejecucion anterior, con
    la misma semilla HillClimbing, TabuSearch y KernelTPE daban otro resultado, y la curva
    se acumulaba. Un segundo `run()`, con la misma semilla o con otra, tiene que dar lo
    mismo que un objeto nuevo."""
    def fitness(solucion):
        return (solucion["x"] - 1.0) ** 2

    def construir(semilla):
        dominio = Domain()
        dominio.define_real("x", -5.0, 5.0)
        algoritmo = _f59_algoritmo(nombre, dominio, fitness)
        algoritmo.seed = semilla
        return algoritmo

    def resultado(algoritmo, mejor):
        return mejor.get_fitness(), list(algoritmo.best_solution_fitnesses), len(algoritmo.current_solutions)

    reutilizado = construir(3)
    reutilizado.run()
    for semilla in (3, 8):
        reutilizado.seed = semilla
        nuevo = construir(semilla)
        assert resultado(reutilizado, reutilizado.run()) == resultado(nuevo, nuevo.run()), f"semilla {semilla}"


# --------------------------------------------------------------------------------
# F-64 · Un checkpoint olvidado sustituye en silencio la configuracion de otro experimento
# --------------------------------------------------------------------------------

def _f64_corta(algoritmo):
    """Ejecuta el algoritmo y lo para en la primera evaluacion, dejando su checkpoint."""
    original = algoritmo.fitness_function

    def para(solucion):
        algoritmo.request_stop()
        return original(solucion)

    algoritmo.fitness_function = para
    algoritmo.run()
    algoritmo.fitness_function = original


def test_f64_un_checkpoint_de_otro_experimento_se_rechaza_diciendo_que_difiere(tmp_path):
    """F-64: `_restore` solo comprobaba la clase y la version, y `__dict__.update` pisaba
    el dominio, la semilla y los parametros: otro experimento con la misma ruta de
    checkpoint continuaba el viejo sin aviso y devolvia una solucion de otro dominio.
    Tiene que rechazarse diciendo que difiere; el mismo experimento sigue continuando."""
    from metagen.metaheuristics import RandomSearch

    ruta = str(tmp_path / "run.ckpt")

    def dominio(maximo):
        d = Domain()
        d.define_real("x", -maximo, maximo)
        return d

    def fitness(solucion):
        return solucion["x"] ** 2

    _f64_corta(RandomSearch(dominio(100.0), fitness, population_size=5, max_iterations=30, seed=0, checkpoint=ruta))
    assert os.path.exists(ruta)

    otro = RandomSearch(dominio(1.0), fitness, population_size=3, max_iterations=4, seed=5, checkpoint=ruta)
    with pytest.raises(ValueError) as error:
        otro.run()
    for diferencia in ("domain", "population_size", "max_iterations", "seed"):
        assert diferencia in str(error.value)
    assert os.path.exists(ruta), "rechazarlo no puede borrar el checkpoint del otro experimento"

    # Lo que no es configuracion, donde escribir, no cuenta: el mismo experimento continua.
    mismo = RandomSearch(dominio(100.0), fitness, population_size=5, max_iterations=30, seed=0, checkpoint=ruta,
                         history=str(tmp_path / "historia.jsonl"))
    reanudado = mismo.run()
    sin_cortar = RandomSearch(dominio(100.0), fitness, population_size=5, max_iterations=30, seed=0).run()
    assert reanudado.get_fitness() == sin_cortar.get_fitness()


# --------------------------------------------------------------------------------
# F-65 · El informe omite parametros reales y muestra uno que no es del algoritmo
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre", ["RandomSearch", "SA", "HillClimbing", "TabuSearch", "GA", "SSGA", "TPE",
                                    "KernelTPE", "Memetic"])
def test_f65_el_informe_muestra_todos_los_parametros_del_algoritmo_y_solo_esos(nombre, tmp_path):
    """F-65: el informe listaba los atributos de una tupla fija, `reporting.PARAMETERS`, que
    tuviera el objeto: omitia `mutation_rate` y `tournament_size` de GA, `tabu_size` de
    HillClimbing, `n_candidates` y `prior_weight` de KernelTPE y `max_iterations` de Memetic
    (que lo guardaba como `max_generations`), y a KernelTPE le atribuia `candidate_pool_size`,
    que no es parametro suyo. Tiene que mostrar cada argumento del constructor con su valor."""
    import inspect
    from metagen.reporting import _summary

    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)
    historia = str(tmp_path / "historia.jsonl")
    algoritmo = _f59_algoritmo(nombre, dominio, lambda solucion: solucion["x"] ** 2)
    algoritmo.history_file = historia
    filas = dict(_summary(algoritmo))
    firma = inspect.signature(type(algoritmo).__init__).parameters
    fuera = {"self", "domain", "fitness_function", "refit", "initial_solutions"}
    for parametro in firma:
        if parametro not in fuera:
            assert parametro in filas, f"{nombre}: el informe no muestra {parametro}"
    assert all(fila in firma or fila in ("algorithm", "stop reason", "evaluations", "seconds", "iterations",
                                         "best fitness") for fila in filas), sorted(filas)
    assert filas["history"] == historia
    assert filas["max_iterations"] == str(algoritmo.parameters()["max_iterations"])


# --------------------------------------------------------------------------------
# F-66 · RandomSearch con un individuo no busca, y con solo un presupuesto no termina
# --------------------------------------------------------------------------------

def test_f66_random_search_exige_dos_individuos_y_con_dos_busca():
    """F-66: con `population_size=1` el unico individuo era a la vez la elite, que se
    conserva, y el peor, que se descarta: no se mutaba ni se evaluaba nada, y con
    `max_evaluations` como unico limite el bucle no terminaba nunca. Tiene que rechazarse
    al construirlo, como en GA y SSGA, y con dos individuos cada iteracion evalua."""
    from metagen.metaheuristics import RandomSearch

    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)

    def fitness(solucion):
        return solucion["x"] ** 2

    with pytest.raises(ValueError, match="at least 2"):
        RandomSearch(dominio, fitness, population_size=1, max_evaluations=10)
    algoritmo = RandomSearch(dominio, fitness, population_size=2, max_evaluations=12, seed=0)
    algoritmo.run()
    assert algoritmo.stop_reason == "max_evaluations" and algoritmo.evaluations >= 12


# --------------------------------------------------------------------------------
# F-67 · SA no arranca del mejor del warmup, como promete su docstring
# --------------------------------------------------------------------------------

def test_f67_sa_empieza_a_caminar_desde_lo_mejor_que_evaluo():
    """F-67: la docstring de `warmup_iterations` dice que el paseo empieza en la mejor de las
    soluciones del warmup, pero `initialize` sorteaba un punto nuevo y el paseo arrancaba de
    ahi: el warmup solo servia como candidato a mejor. La primera iteracion tiene que
    caminar desde lo mejor evaluado hasta ese momento, sin gastar mas evaluaciones."""
    from metagen.metaheuristics import SA

    class SAQueMiraDondeEmpieza(SA):
        def iterate(self, solutions):
            if not hasattr(self, "punto_de_partida"):
                self.punto_de_partida = solutions[0].get_fitness()
                self.evaluado_antes = list(valores)
            return super().iterate(solutions)

    for semilla in range(8):
        dominio = Domain()
        dominio.define_real("x", -10.0, 10.0)
        valores = []

        def fitness(solucion):
            valores.append(solucion["x"] ** 2)
            return valores[-1]

        algoritmo = SAQueMiraDondeEmpieza(dominio, fitness, warmup_iterations=5, max_iterations=3, seed=semilla)
        algoritmo.run()
        assert len(algoritmo.evaluado_antes) == 5 + 1, "arrancar del mejor no gasta evaluaciones"
        assert algoritmo.punto_de_partida == min(algoritmo.evaluado_antes), f"semilla {semilla}"


# --------------------------------------------------------------------------------
# F-68 · El vecindario de HillClimbing encoge para siempre en dominios discretos
# --------------------------------------------------------------------------------

def test_f68_hill_climbing_mantiene_su_vecindario_en_un_dominio_discreto():
    """F-68: sin `gamma_config`, cada iteracion generaba tantos vecinos como tenia el
    vecindario anterior, que ya no incluia los vecinos tabu: en un dominio discreto el
    tamano solo podia bajar, hasta un vecino, y la ejecucion gastaba menos de la mitad de
    las evaluaciones que anuncia la docstring. F-54 lo arreglo solo con `gamma_config`.
    Cada iteracion tiene que generar `population_size` vecinos."""
    from metagen.metaheuristics import HillClimbing

    for semilla in range(4):
        dominio = Domain()
        dominio.define_integer("a", 0, 6)
        dominio.define_integer("b", 0, 6)
        dominio.define_categorical("c", ["x", "y", "z"])
        evaluaciones = [0]

        def fitness(solucion):
            evaluaciones[0] += 1
            return (solucion["a"] - 3) ** 2 + (solucion["b"] - 1) ** 2 + (solucion["c"] != "y")

        HillClimbing(dominio, fitness, population_size=10, warmup_iterations=5, max_iterations=30, seed=semilla).run()
        assert evaluaciones[0] == 10 * (5 + 1 + 30), f"semilla {semilla}: {evaluaciones[0]}"


# --------------------------------------------------------------------------------
# F-69 · pandemic_duration=N hace N + 1 iteraciones
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre", ["CVOA", "ProbabilisticCVOA"])
@pytest.mark.parametrize("duracion", [1, 5])
def test_f69_una_cepa_hace_tantas_iteraciones_como_pandemic_duration(nombre, duracion):
    """F-69: la cepa paraba con `time > pandemic_duration`, despues de N + 1 iteraciones,
    contra su docstring («Iterations the strain runs») y contra el Java original de los
    autores (`while (epidemic && time < max_time)` desde 0, N iteraciones). Con una
    pandemia que no se apaga antes, una cepa tiene que hacer exactamente N."""
    from metagen.metaheuristics import ProbabilisticCVOA, StrainProperties
    from metagen.metaheuristics.cvoa.cvoa import CVOA
    from metagen.metaheuristics.cvoa.local_state import LocalPandemicState

    clase = {"CVOA": CVOA, "ProbabilisticCVOA": ProbabilisticCVOA}[nombre]
    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_real("y", -5.0, 5.0)

    def fitness(solucion):
        return solucion["x"] ** 2 + solucion["y"] ** 2

    iteraciones = []

    class Contada(clase):
        def iterate(self, solutions):
            iteraciones.append(self.time)
            return super().iterate(solutions)

    set_seed(2)
    estado = LocalPandemicState(Solution(dominio))
    Contada(estado, dominio, fitness, StrainProperties("S1", pandemic_duration=duracion)).run()
    assert len(iteraciones) == duracion, iteraciones


# --------------------------------------------------------------------------------
# F-70 · DistributedCVOA sin Ray no dice que hay que instalarlo
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("importacion", [
    "from metagen.metaheuristics import DistributedCVOA",
    "from metagen.metaheuristics.cvoa.distributed_cvoa import DistributedCVOA",
])
def test_f70_distributed_cvoa_sin_ray_dice_como_instalarlo(importacion):
    """F-70: `cvoa/ray_tools.py` importaba Ray sin mas, asi que pedir `DistributedCVOA` sin Ray
    daba el «No module named 'ray'» de Python, mientras que el lanzador distribuido y una
    ejecucion distribuida decian que extra instalar. Las dos rutas tienen que decirlo."""
    codigo = f"import sys\nsys.modules['ray'] = None\n{importacion}\n"
    hecho = subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True)
    assert hecho.returncode != 0
    assert "pip install pymetagen-datalabupo[distributed]" in hecho.stderr, hecho.stderr[-400:]


# --------------------------------------------------------------------------------
# F-71 · KernelTPE colapsa sus propuestas a la longitud minima en una estructura dinamica
# --------------------------------------------------------------------------------

def test_f71_kernel_tpe_aprende_la_longitud_de_una_estructura_dinamica():
    """F-71: la longitud de cada candidato salia de su inicializacion al azar, no del modelo,
    y las propuestas acababan en la longitud 1, la peor region: con una estructura de 1 a 10
    enteros cuya mejor longitud es 8, el 78 % de las ultimas propuestas (cinco semillas; entre
    el 62 % y el 93 % en cada una). La longitud se saca ahora de un modelo de las longitudes de
    los mejores y puntua una vez: el 24 % (ninguna semilla por encima del 37 %)."""
    from collections import Counter

    from metagen.metaheuristics import KernelTPE

    dominio = Domain()
    dominio.define_dynamic_structure("v", 1, 10)
    dominio.set_structure_to_integer("v", 0, 6)
    proporciones = []
    for semilla in range(5):
        longitudes = []

        def fitness(solucion):
            longitudes.append(len(solucion["v"]))
            return 3 * abs(len(solucion["v"]) - 8) + sum(abs(x - 3) for x in solucion["v"])

        KernelTPE(dominio, fitness, seed=semilla, max_iterations=120).run()
        proporciones.append(Counter(longitudes[-60:])[1] / 60)
    assert sum(proporciones) / len(proporciones) < 0.5, proporciones


# --------------------------------------------------------------------------------
# F-72 · Con un presupuesto pequeno, TPE y KernelTPE no llegan a usar su modelo
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("nombre", ["TPE", "KernelTPE"])
def test_f72_con_presupuesto_el_modelo_llega_a_usarse(nombre):
    """F-72: con los valores por defecto, el warmup y la inicializacion costaban 220
    evaluaciones en TPE y 120 en KernelTPE, asi que `max_evaluations=100` era muestreo
    aleatorio: cero iteraciones del modelo. Sin `warmup_iterations`, el warmup se reduce para
    que con la inicializacion no pase de una cuarta parte del presupuesto; si se da, se
    respeta."""
    from metagen.metaheuristics import TPE, KernelTPE

    clase = {"TPE": TPE, "KernelTPE": KernelTPE}[nombre]
    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)

    def fitness(solucion):
        return solucion["x"] ** 2

    acotado = clase(dominio, fitness, max_evaluations=100, seed=0)
    acotado.run()
    assert len(acotado.history) > 0, "el modelo no llega a ejecutarse"
    assert acotado.population_size * (acotado.warmup_iterations + 1) <= 100 // 4 or acotado.warmup_iterations == 0
    dado = clase(dominio, fitness, max_evaluations=100, warmup_iterations=3, seed=0)
    assert dado.warmup_iterations == 3
    sin_presupuesto = clase(dominio, fitness, seed=0)
    assert sin_presupuesto.warmup_iterations == clase.default_warmup_iterations


# --------------------------------------------------------------------------------
# F-73 · La mutacion de una estructura dinamica ignora el limite de alteracion en un tercio
# --------------------------------------------------------------------------------

def test_f73_la_mutacion_de_una_estructura_dinamica_respeta_el_limite():
    """F-73: de las tres acciones de `Structure.mutate` en una dinamica, la tercera (cambiar
    la longitud y alterar) llamaba a `_alterate()` sin el limite, asi que resorteaba los
    elementos en todo su dominio: con `RelativeAlteration(0.1)` sobre reales en [0, 100], 904
    de 3000 mutaciones movian un elemento mas de 10. Ninguna tiene que pasarse."""
    from metagen.framework import RelativeAlteration

    set_seed(0)
    dominio = Domain()
    dominio.define_dynamic_structure("v", 5, 6)
    dominio.set_structure_to_real("v", 0.0, 100.0)
    lejos = 0
    for _ in range(1500):
        solucion = Solution(dominio)
        solucion["v"] = [50.0] * 5
        solucion.get("v").mutate(alteration_limit=RelativeAlteration(0.1))
        lejos += any(abs(x - 50.0) > 10.0 + 1e-9 for x in solucion["v"][:5])
    assert lejos == 0, f"{lejos} de 1500 mutaciones se salen del limite"


def test_f73_los_pasos_de_un_prisma_de_trigen_se_resortean_al_cambiar_de_longitud():
    """F-73 deja a los pasos de un prisma de TriGen como estaban: al cambiar de longitud, se
    resortean en todo su dominio, que es como su busqueda explora las formas (con el limite,
    la recuperacion media del ejemplo de la documentacion bajaba de 0,645 a 0,535). Tambien los
    hijos de un cruce, que antes nacian como GAStructure."""
    from metagen.metaheuristics.trigen.shape import PrismShape, _PrismSteps

    forma = PrismShape(neighborhood=4, pixels=(4, 20))
    dominio = forma.domain((10, 10, 6), [(2, 5), (2, 5), (3, 6)])
    set_seed(1)
    padre, madre = Solution(dominio, connector=dominio.get_connector()), Solution(dominio, connector=dominio.get_connector())
    assert type(padre.get("steps")) is _PrismSteps and _PrismSteps.limit_after_resizing is False
    hijo, _ = padre.get("steps").crossover(madre.get("steps"))
    assert type(hijo) is _PrismSteps


# --------------------------------------------------------------------------------
# F-74 · Asignar un grupo con un diccionario parcial borra sus otras variables
# --------------------------------------------------------------------------------

def _f74_dominio():
    dominio = Domain()
    dominio.define_group("g")
    dominio.define_integer_in_group("g", "a", 0, 5)
    dominio.define_real_in_group("g", "b", 0.0, 1.0)
    return dominio


def test_f74_asignar_parte_de_un_grupo_conserva_el_resto():
    """F-74: `_set_sub_solution` vaciaba el grupo antes de poner lo dado, asi que
    `s['g'] = {'a': 2}` dejaba el grupo sin `b`. Se cambian solo las variables dadas."""
    set_seed(0)
    solucion = Solution(_f74_dominio())
    antes = solucion["g"]["b"]
    solucion["g"] = {"a": 2}
    assert solucion["g"] == {"a": 2, "b": antes}
    with pytest.raises(ValueError):
        solucion["g"] = 3


def test_f74_una_solucion_inicial_con_parte_de_un_grupo_rellena_el_resto():
    """F-74: `initial_solutions=[{'g': {'a': 2}}]`, que la documentacion dice que sortea lo que
    falta, acababa en un KeyError dentro de la fitness; y un valor que no es un diccionario
    daba un AttributeError en vez de un ValueError."""
    from metagen.metaheuristics import RandomSearch

    vistos = []

    def fitness(solucion):
        vistos.append(dict(solucion["g"]))
        return solucion["g"]["a"] + solucion["g"]["b"]

    RandomSearch(_f74_dominio(), fitness, population_size=4, max_iterations=1, initial_solutions=[{"g": {"a": 2}}],
                 seed=0).run()
    assert vistos[0]["a"] == 2 and 0.0 <= vistos[0]["b"] <= 1.0
    with pytest.raises(ValueError):
        RandomSearch(_f74_dominio(), fitness, population_size=4, max_iterations=1, initial_solutions=[{"g": 3}],
                     seed=0).run()


# --------------------------------------------------------------------------------
# F-75: el dominio aceptaba limites NaN o infinitos y valores fuera de la rejilla del
# paso, y los parametros de las metaheuristicas no se validaban (X-11/Y-14 y X-12/Y-15
# de la auditoria independiente).
# --------------------------------------------------------------------------------

def test_f75_el_dominio_rechaza_limites_no_finitos_y_valores_fuera_de_la_rejilla():
    """F-75: `define_real('x', 0, nan)` se aceptaba y cada sorteo daba NaN;
    `define_integer('n', 0, 10.5)` tambien; y un valor fuera de la rejilla del paso, o NaN,
    pasaba la comprobacion del dominio."""
    import math

    for limites in ((0.0, math.nan), (-math.inf, 1.0), (0.0, math.inf)):
        with pytest.raises(ValueError):
            Domain().define_real("x", *limites)
    for limites in ((0, 10.5), (0.5, 10), (True, 10)):
        with pytest.raises(ValueError):
            Domain().define_integer("n", *limites)
    with pytest.raises(ValueError):
        Domain().define_integer("n", 0, 10, 2.5)

    dominio = Domain()
    dominio.define_real("x", 0.0, 1.0, 0.1)
    dominio.define_integer("n", 1, 10, 3)
    dominio.define_real("y", 0.0, 1.0)
    nucleo = dominio.get_core()
    assert nucleo.check("x", 0.1 * 3)  # 0.30000000000000004: en la rejilla, con su redondeo
    assert not nucleo.check("x", 0.25)
    assert nucleo.check("n", 7) and not nucleo.check("n", 6)
    assert not nucleo.check("y", math.nan)
    solucion = Solution(dominio)
    for nombre, valor in (("x", 0.25), ("n", 6), ("y", math.nan)):
        with pytest.raises(ValueError):
            solucion.set(nombre, valor)


def _f75_dominio(genetico):
    from metagen.metaheuristics import GAConnector

    dominio = Domain(GAConnector()) if genetico else Domain()
    dominio.define_real("x", -5.0, 5.0)
    return dominio


_F75_PARAMETROS = [
    ("GA", {"tournament_size": 0}), ("GA", {"mutation_rate": 7}), ("GA", {"max_iterations": -3}),
    ("GA", {"population_size": 2.5}), ("SSGA", {"mutation_rate": -1}), ("SA", {"initial_temp": 0}),
    ("SA", {"initial_temp": -5}), ("SA", {"cooling_rate": 1.5}), ("SA", {"neighbor_population_size": 0}),
    ("HillClimbing", {"alteration_limit": -1}), ("HillClimbing", {"warmup_iterations": -2}),
    ("TabuSearch", {"tabu_radius": -0.1}), ("TPE", {"candidate_pool_size": 0}), ("KernelTPE", {"n_candidates": 0}),
    ("Memetic", {"neighbor_population_size": 0}), ("RandomSearch", {"max_iterations": 2.5}),
]


@pytest.mark.parametrize("nombre,parametros", _F75_PARAMETROS,
                         ids=[f"{nombre}-{next(iter(p))}={next(iter(p.values()))}" for nombre, p in _F75_PARAMETROS])
def test_f75_un_parametro_invalido_se_rechaza_al_construir(nombre, parametros):
    """F-75: GA con `tournament_size=0` fallaba en la primera iteracion con
    'min() arg is an empty sequence'; SA con `initial_temp=-5` comparaba con un complejo; y
    `cooling_rate=1.5` o un `alteration_limit` negativo corrian sin buscar y sin avisar."""
    import metagen.metaheuristics as metaheuristicas

    clase = getattr(metaheuristicas, nombre)
    dominio = _f75_dominio(nombre in ("GA", "SSGA", "Memetic"))
    with pytest.raises(ValueError, match=next(iter(parametros))):
        clase(dominio, lambda solucion: solucion["x"] ** 2, **parametros)


@pytest.mark.parametrize("valor", [None, "3.5", [1.0, 2.0]])
def test_f75_una_fitness_que_no_devuelve_un_numero_lo_dice(valor):
    """F-75: una fitness que devolvia None fallaba en la primera comparacion
    ('<' not supported between NoneType...), y un array al escribir el historial, lejos de la
    funcion que lo devolvio."""
    import numpy as np
    from metagen.metaheuristics import RandomSearch

    devuelto = np.array(valor) if isinstance(valor, list) else valor

    def mi_fitness(solucion):
        return devuelto

    with pytest.raises(TypeError, match="mi_fitness"):
        RandomSearch(_f75_dominio(False), mi_fitness, population_size=3, max_iterations=1, seed=0).run()
    # Lo que si es un numero se acepta tal cual o convertido: un array de NumPy de dimension 0.
    resultado = RandomSearch(_f75_dominio(False), lambda solucion: np.array(2.5), population_size=3,
                             max_iterations=1, seed=0).run()
    assert resultado.get_fitness() == 2.5


# --------------------------------------------------------------------------------
# F-76: CVOA no admitia presupuesto, y con las propiedades por defecto una pandemia
# sobre un dominio continuo hace cientos de miles de evaluaciones (Y-12 de la auditoria
# independiente).
# --------------------------------------------------------------------------------

def _f76_dominio():
    dominio = Domain()
    for nombre in "abcd":
        dominio.define_real(nombre, -5.0, 5.0)
    return dominio


@pytest.mark.parametrize("cepas", [1, 3])
@pytest.mark.parametrize("clase", ["CVOA", "ProbabilisticCVOA"])
def test_f76_cvoa_no_pasa_de_max_evaluations(clase, cepas):
    """F-76: `cvoa_launcher` no tenia `max_evaluations` ni `timeout`; con una fitness que
    entrena un modelo, la configuracion por defecto no terminaba en la practica. El
    presupuesto es de toda la pandemia y se comprueba antes de cada evaluacion: una
    iteracion llega a hacer decenas de miles."""
    import threading

    import metagen.metaheuristics as metaheuristicas
    from metagen.metaheuristics import StrainProperties, cvoa_launcher

    valores = []
    cerrojo = threading.Lock()

    def fitness(solucion):
        valor = sum((solucion[nombre] - 0.3) ** 2 for nombre in "abcd")
        with cerrojo:
            valores.append(valor)
        return valor

    mejor = cvoa_launcher([StrainProperties(f"S{i}") for i in range(cepas)], _f76_dominio(), fitness, seed=3,
                          strain_class=getattr(metaheuristicas, clase), max_evaluations=1000)
    assert len(valores) == 1000
    assert mejor.get_fitness() == min(valores)


def test_f76_cvoa_con_timeout_termina_a_tiempo():
    """F-76: sin presupuesto esta pandemia tarda mas de medio minuto; con `timeout` acaba
    poco despues de el, porque lo que queda de la iteracion no se recorre."""
    import time

    from metagen.metaheuristics import StrainProperties, cvoa_launcher

    inicio = time.perf_counter()
    mejor = cvoa_launcher([StrainProperties()], _f76_dominio(), lambda s: sum(s[n] ** 2 for n in "abcd"), seed=3,
                          timeout=0.5)
    assert time.perf_counter() - inicio < 10
    assert mejor.get_fitness() < math.inf


@pytest.mark.parametrize("presupuesto", [{"max_evaluations": 0}, {"max_evaluations": 2.5}, {"timeout": -1},
                                         {"timeout": math.inf}])
def test_f76_un_presupuesto_invalido_se_rechaza(presupuesto):
    from metagen.metaheuristics import StrainProperties, cvoa_launcher

    with pytest.raises(ValueError):
        cvoa_launcher([StrainProperties()], _f76_dominio(), lambda s: s["a"], **presupuesto)


def test_f76_cvoa_distribuido_no_pasa_de_max_evaluations():
    """F-76: en Ray el presupuesto lo lleva el actor del estado de la pandemia, y lo
    comparten la cepa y todas sus tareas."""
    ray = pytest.importorskip("ray")
    from metagen.metaheuristics import StrainProperties, distributed_cvoa_launcher

    arrancado_aqui = not ray.is_initialized()
    if arrancado_aqui:
        ray.init(num_cpus=2, include_dashboard=False, ignore_reinit_error=True)
    try:
        @ray.remote
        class Contador:
            def __init__(self):
                self.n = 0

            def sumar(self):
                self.n += 1

            def total(self):
                return self.n

        contador = Contador.remote()

        def fitness(solucion):
            ray.get(contador.sumar.remote())
            return (solucion["a"] - 0.3) ** 2 + solucion["b"] ** 2

        dominio = Domain()
        dominio.define_real("a", -5.0, 5.0)
        dominio.define_real("b", -5.0, 5.0)
        mejor = distributed_cvoa_launcher([StrainProperties("S1")], dominio, fitness, seed=2, max_evaluations=150)
        assert ray.get(contador.total.remote()) == 150
        assert mejor.get_fitness() < math.inf
    finally:
        if arrancado_aqui and ray.is_initialized():
            ray.shutdown()


# --------------------------------------------------------------------------------
# F-77: dos ejecuciones con semilla en hilos simultaneos se resembraban los generadores
# del proceso y se robaban numeros la una a la otra (X-04 de la auditoria independiente).
# --------------------------------------------------------------------------------

def _f77_dominio():
    from metagen.metaheuristics import GAConnector

    dominio = Domain(GAConnector())
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_integer("n", 0, 50)
    return dominio


def _f77_fitness(solucion):
    import time

    # Suelta el GIL, como cualquier entrenamiento de NumPy o scikit-learn: los hilos se
    # alternan en mitad de la ejecucion.
    time.sleep(0.0003)
    return (solucion["x"] - 1.0) ** 2 + abs(solucion["n"] - 7)


@pytest.mark.parametrize("nombre", ["RandomSearch", "GA", "SA", "TPE"])
def test_f77_ejecuciones_con_semilla_en_hilos_dan_lo_mismo_que_solas(nombre):
    """F-77: `run()` sembraba los generadores del proceso, compartidos por todos los hilos;
    cuatro ejecuciones en un ThreadPoolExecutor daban otra cosa que en secuencia, 12 de 12
    veces en cada algoritmo."""
    from concurrent.futures import ThreadPoolExecutor

    import metagen.metaheuristics as metaheuristicas

    clase = getattr(metaheuristicas, nombre)

    def mejor(semilla):
        return clase(_f77_dominio(), _f77_fitness, seed=semilla, max_iterations=6).run().get_fitness()

    solas = [mejor(semilla) for semilla in range(4)]
    with ThreadPoolExecutor(4) as hilos:
        assert list(hilos.map(mejor, range(4))) == solas


def test_f77_trigen_con_semilla_en_hilos_da_lo_mismo_que_solo():
    from concurrent.futures import ThreadPoolExecutor

    from metagen.metaheuristics import TriGen
    from metagen.triclustering import plant

    cubo, _ = plant((40, 8, 8), [(10, 3, 4)], pattern="additive", noise=0.05, seed=0)

    def encontrados(semilla):
        return [t.fitness for t in TriGen(cubo, n_triclusters=2, generations=5, population_size=20,
                                          min_sizes=(3, 2, 2), seed=semilla).run()]

    solos = [encontrados(semilla) for semilla in range(3)]
    with ThreadPoolExecutor(3) as hilos:
        assert list(hilos.map(encontrados, range(3))) == solos


def test_f77_los_generadores_del_hilo_se_anidan_y_guardan_su_estado():
    """F-77: al salir de un `own_generators` anidado se borraban los del hilo, y el de fuera
    seguia con los del proceso; `get_state`, `set_state`, `set_seed` y `spawn_seed`
    trabajaban siempre sobre los del proceso, asi que un checkpoint o una ejecucion en Ray
    dentro de un hilo con semilla no se reproducian."""
    from metagen.framework.rng import get_rng, get_state, own_generators, set_state, spawn_seed

    set_seed(5)
    proceso = random.Random(5)
    assert get_rng().random() == proceso.random()
    with own_generators(1):
        referencia = random.Random(1)
        assert get_rng().random() == referencia.random()
        with own_generators(2):
            assert get_rng().random() == random.Random(2).random()
        # El de fuera sigue donde estaba, no en los del proceso.
        assert get_rng().random() == referencia.random()
        estado = get_state()
        siguiente = (get_rng().random(), spawn_seed())
        set_state(estado)
        assert (get_rng().random(), spawn_seed()) == siguiente
        set_seed(1)
        assert get_rng().random() == random.Random(1).random()
    # Nada de lo de dentro ha tocado los del proceso.
    assert get_rng().random() == proceso.random()


# --------------------------------------------------------------------------------
# F-78: GA y Memetic criaban una pareja de hijos mas de la que cabia en la poblacion y
# recortaban la lista por posicion, asi que los dos ultimos se evaluaban (y en Memetic
# pasaban por su busqueda local) para tirarse; con poblacion 2 no entraba ningun hijo
# (AUD-003 de AUDITORIA-2026-11-16.md; X-13 e Y-11 de la auditoria independiente).
# --------------------------------------------------------------------------------

def _f78_dominio():
    from metagen.metaheuristics import GAConnector

    dominio = Domain(GAConnector())
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_real("y", -5.0, 5.0)
    return dominio


@pytest.mark.parametrize("tamano,elites", [(2, 1), (3, 1), (5, 2), (10, 2)])
@pytest.mark.parametrize("nombre,por_hijo", [("GA", 1), ("Memetic", 4)])
def test_f78_cada_generacion_evalua_solo_los_hijos_que_entran(nombre, por_hijo, tamano, elites):
    """F-78: un GA de 10 evaluaba 10 hijos por generacion y conservaba 8; un Memetic de 10
    gastaba 44 evaluaciones de 154 en hijos descartados. Ahora cada generacion cria los
    `tamano - elites` hijos que caben (con un numero impar, el ultimo par da uno solo, y
    solo ese se evalua); con 2 o 3 individuos hay una sola elite."""
    import metagen.metaheuristics as metaheuristicas

    llamadas = []

    def fitness(solucion):
        llamadas.append(1)
        return solucion["x"] ** 2 + solucion["y"] ** 2

    opciones = {"neighbor_population_size": 3} if nombre == "Memetic" else {}
    busqueda = getattr(metaheuristicas, nombre)(_f78_dominio(), fitness, population_size=tamano, max_iterations=10,
                                                seed=1, **opciones)
    busqueda.run()
    assert len(llamadas) == tamano + 10 * (tamano - elites) * por_hijo
    assert len(busqueda.current_solutions) == tamano


@pytest.mark.parametrize("nombre", ["GA", "Memetic"])
def test_f78_una_poblacion_de_dos_evoluciona(nombre):
    """F-78: con poblacion 2 las dos elites ocupaban toda la poblacion y ningun hijo entraba:
    la poblacion era la inicial para siempre."""
    import metagen.metaheuristics as metaheuristicas

    opciones = {"neighbor_population_size": 3} if nombre == "Memetic" else {}
    busqueda = getattr(metaheuristicas, nombre)(_f78_dominio(), lambda s: s["x"] ** 2 + s["y"] ** 2,
                                                population_size=2, max_iterations=10, seed=0, **opciones)
    busqueda.run()
    # La poblacion misma cambia, no solo el mejor visto: antes los hijos podian mejorar
    # el mejor de la ejecucion sin entrar nunca en la poblacion.
    medias = [registro["mean"] for registro in busqueda.history]
    assert len(set(medias)) > 1
    assert medias[-1] < medias[0]


# --------------------------------------------------------------------------------
# F-79: el radio tabu de TabuSearch no se aplicaba a los numeros de una estructura, que se
# comparaba por igualdad (AUD-006 de AUDITORIA-2026-11-16.md).
# --------------------------------------------------------------------------------

def test_f79_el_radio_tabu_se_aplica_a_los_elementos_de_una_estructura():
    """F-79: con una estructura de dos reales en [0, 1], un punto a 0,0001 del visitado no
    era tabu, y con los mismos dos reales sueltos si: en un dominio de vectores la lista tabu
    no prohibia nada."""
    from metagen.metaheuristics import TabuSearch

    dominio = Domain()
    dominio.define_static_structure("v", 2)
    dominio.set_structure_to_real("v", 0.0, 1.0)
    dominio.define_dynamic_structure("d", 1, 3)
    dominio.set_structure_to_integer("d", 0, 100)
    busqueda = TabuSearch(dominio, lambda solucion: 0.0)

    visitado, cerca, lejos, otra_longitud = (Solution(dominio) for _ in range(4))
    for solucion, v, d in ((visitado, [0.5, 0.5], [50, 50]), (cerca, [0.5001, 0.5], [50, 51]),
                           (lejos, [0.9, 0.5], [50, 50]), (otra_longitud, [0.5, 0.5], [50, 50, 50])):
        solucion.set("v", v)
        solucion.set("d", d)
    busqueda.tabu_list.append(visitado)
    assert busqueda.is_tabu(cerca)
    assert not busqueda.is_tabu(lejos)
    assert not busqueda.is_tabu(otra_longitud)


# --------------------------------------------------------------------------------
# F-80: con varias cepas en hilos, la cepa que se llevaba la ultima evaluacion del
# presupuesto podia devolver infinito sin evaluar (F-76).
# --------------------------------------------------------------------------------

def test_f80_la_ultima_evaluacion_del_presupuesto_se_evalua_aunque_otra_cepa_lo_agote():
    """F-80: `BudgetedFitness` decidia por la marca `spent`, que comparten las cepas en hilos:
    si la cepa A se llevaba la ultima evaluacion y la B, justo despues, veia el presupuesto
    agotado y ponia la marca, A leia la marca y devolvia infinito sin evaluar; con un
    presupuesto de 1000 se hacian 999 (en el CI, tres cepas de ProbabilisticCVOA). El
    intercalado se reproduce con un estado que pone la marca al conceder la evaluacion."""
    from metagen.metaheuristics.cvoa.common_tools import BudgetedFitness

    llamadas = []

    class EstadoQueSeAgotaEnMedio:
        envoltorio = None

        def take_evaluation(self):
            # Otra cepa agota el presupuesto entre la concesion y la evaluacion.
            self.envoltorio.spent = True
            return True

    estado = EstadoQueSeAgotaEnMedio()
    fitness = BudgetedFitness(lambda solucion: llamadas.append(1) or 2.0, estado)
    estado.envoltorio = fitness
    assert fitness(object()) == 2.0
    assert llamadas == [1]
    # Y a partir de ahi, sin preguntar ni evaluar.
    assert fitness(object()) == math.inf and llamadas == [1]


# --------------------------------------------------------------------------------
# F-81: asignar un valor a una solucion consumia numeros aleatorios, porque el valor se
# construia sorteando y se sobrescribia al instante; los hijos del cruce nacian como
# soluciones aleatorias enteras (AUD-009 de AUDITORIA-2026-11-16.md).
# --------------------------------------------------------------------------------

def test_f81_asignar_un_valor_no_consume_numeros_aleatorios():
    """F-81: tras `set_seed(1)`, `solucion.set("i", 3)` o asignar una lista a una estructura
    cambiaban el estado del generador: cualquier asignacion de mas movia la secuencia de
    toda la ejecucion que venia detras."""
    from metagen.framework.rng import get_numpy_rng, get_rng, get_state

    dominio = Domain()
    dominio.define_integer("i", 0, 10)
    dominio.define_real("r", 0.0, 1.0)
    dominio.define_categorical("c", ["a", "b"])
    dominio.define_dynamic_structure("v", 1, 5)
    dominio.set_structure_to_integer("v", 0, 9)
    dominio.define_static_structure("w", 2)
    dominio.set_structure_to_real("w", 0.0, 1.0)
    solucion = Solution(dominio)
    set_seed(1)
    antes = get_state()
    for nombre, valor in (("i", 3), ("r", 0.5), ("c", "b"), ("v", [1, 2, 3]), ("w", [0.1, 0.2])):
        solucion.set(nombre, valor)
    assert get_state()["random"] == antes["random"]
    assert get_numpy_rng().bit_generator.state == antes["numpy"]
    assert get_rng().random() == random.Random(1).random()


# --------------------------------------------------------------------------------
# F-82: HillClimbing descartaba el mejor vecino de su vecindario inicial (X-14 e Y-07 de
# la auditoria independiente).
# --------------------------------------------------------------------------------

def test_f82_hill_climbing_empieza_por_lo_mejor_que_evaluo_al_inicializar():
    """F-82: `initialize` evaluaba un punto y sus vecinos y devolvia el punto como mejor, aunque
    un vecino fuera mejor: sin warmup y con una iteracion, el mejor devuelto no era el mejor
    evaluado en 12 de 30 ejecuciones."""
    from metagen.metaheuristics import HillClimbing

    for semilla in range(30):
        evaluados = []

        def fitness(solucion):
            valor = (solucion["x"] - 1.3) ** 2 + (solucion["y"] + 0.7) ** 2
            evaluados.append(valor)
            return valor

        dominio = Domain()
        dominio.define_real("x", -5.0, 5.0)
        dominio.define_real("y", -5.0, 5.0)
        busqueda = HillClimbing(dominio, fitness, population_size=10, warmup_iterations=0, max_iterations=1,
                                seed=semilla)
        assert busqueda.run().get_fitness() == min(evaluados)


# --------------------------------------------------------------------------------
# F-83: GaussianProcessSearch salia de la rejilla cuando el paso no divide al rango
# (AUD-010 de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("definir, valor", [
    (lambda dominio: dominio.define_integer("k", 0, 11, step=3), lambda solucion: solucion["k"]),
    (lambda dominio: dominio.define_real("k", 0.0, 1.0, step=0.35), lambda solucion: solucion["k"]),
    (lambda dominio: (dominio.define_dynamic_structure("k", 1, 9, 3), dominio.set_structure_to_real("k", 0.0, 1.0)),
     lambda solucion: len(solucion["k"])),
], ids=["entero 0..11 paso 3", "real 0..1 paso 0.35", "longitud 1..9 paso 3"])
def test_f83_gp_no_sale_de_la_rejilla_cuando_el_paso_no_divide_al_rango(definir, valor):
    """F-83: el extremo del cubo era la cota de la definicion, `high + paso/2`, y no el ultimo punto
    de la rejilla. Si el resto del rango entre el paso es de medio paso o mas, `high` quedaba fuera
    de la rejilla y el dominio lo rechazaba: con la fitness empujando al extremo alto, las tres
    semillas terminaban en `ValueError`."""
    from metagen.metaheuristics import GaussianProcessSearch

    for semilla in range(3):
        dominio = Domain()
        definir(dominio)
        GaussianProcessSearch(dominio, lambda solucion: -valor(solucion), max_evaluations=25, seed=semilla).run()


def test_f83_el_muestreo_de_gp_reparte_por_igual_los_puntos_de_la_rejilla():
    """F-83, el sesgo: con un resto menor que medio paso el valor no salia de la rejilla, pero el
    ultimo punto se llevaba el trozo del cubo que sobra. Entero 0..10 con paso 3: de 2048 puntos de
    Sobol, 630 en el 9 y unos 473 en cada uno de los demas. Desde el 4 dic 2026 el GP es otro (GP2,
    D1 de `metagen-auditoria/mediciones/gp2/SPEC.md`) y llevaba cada coordenada al punto mas
    cercano de la rejilla, con los extremos en 0 y 1: el 0 y el 9 se quedaban con medio hueco cada
    uno. El diseno inicial y los candidatos salen de puntos de Sobol del cubo, asi que la propiedad
    es la misma: cada punto de la rejilla, el mismo trozo del cubo. Ahora el cubo se parte en tantas
    celdas iguales como puntos tiene la rejilla."""
    import collections

    from scipy.stats import qmc

    from metagen.metaheuristics.gp.encoding import build_layout

    dominio = Domain()
    dominio.define_integer("k", 0, 10, step=3)
    hoja = build_layout(dominio).numeric[0]
    puntos = qmc.Sobol(1, scramble=True, seed=0).random(2048)[:, 0]
    recuento = collections.Counter(int(valor) for valor in hoja.decode_array(puntos))
    assert recuento == {0: 512, 3: 512, 6: 512, 9: 512}


# --------------------------------------------------------------------------------
# F-87: GaussianProcessSearch construia entera la rejilla de cada dimension discreta
# (AUD-004 de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_f87_gp_no_construye_la_rejilla_de_un_entero_de_rango_amplio():
    """F-87: cada busqueda local construia la rejilla entera de cada dimension discreta, unos 16
    bytes por valor del rango: con un entero en [0, 2e7], unos 300 MB de pico, y con uno en
    [0, 2**31 - 1] no terminaba. El rango de aqui basta para verlo sin poner en riesgo la memoria
    de la maquina con el codigo de antes."""
    import tracemalloc

    from metagen.metaheuristics import GaussianProcessSearch

    dominio = Domain()
    dominio.define_integer("n", 0, 2 * 10 ** 7)
    dominio.define_real("x", 0.0, 1.0)
    tracemalloc.start()
    try:
        GaussianProcessSearch(dominio, lambda solucion: solucion["x"] + solucion["n"] / 2e7,
                              max_evaluations=14, seed=0).run()
        _, pico = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert pico < 50 * 2 ** 20, f"pico de {pico / 2 ** 20:.0f} MB"


# --------------------------------------------------------------------------------
# P-14: un ajuste fallido del proceso gaussiano no dejaba rastro (AUD-011 de la auditoria
# cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_p14_un_ajuste_fallido_del_proceso_gaussiano_avisa(monkeypatch, caplog):
    """P-14: si el ajuste de los parametros del nucleo fallaba, `fit_regressor` seguia con los
    parametros por defecto sin registrar nada, y la busqueda perdia calidad de modelo sin que se
    supiera. Desde el 4 dic 2026 el ajuste es el de GP2 (`gp/model.py`, `fit`): si falla, avisa y
    sigue con los parametros de partida (las longitudes en la moda de su previa)."""
    import logging

    import numpy as np

    from metagen.metaheuristics.gp import model as modulo

    def falla(*argumentos, **opciones):
        raise RuntimeError("ajuste forzado a fallar")

    monkeypatch.setattr(modulo, "minimize", falla)
    X = np.random.default_rng(0).random((6, 2))
    y = X.sum(axis=1)
    y = (y - y.mean()) / y.std()
    sin_categoricas = np.zeros((6, 0), dtype=np.int64)
    with caplog.at_level(logging.WARNING, logger="metagen_logger"):
        ajustado = modulo.fit(X, sin_categoricas, y, np.zeros(0, dtype=np.int64), False)
    objetivo = modulo._Objective(X, sin_categoricas, y, np.zeros(0, dtype=np.int64), False)
    assert np.allclose(np.log(ajustado.h.numeric_lengths), objetivo.prior_mode())
    assert any("ajuste forzado a fallar" in registro.getMessage() for registro in caplog.records)


# --------------------------------------------------------------------------------
# F-88: el codigo traducido de Optuna (MIT) no llevaba su aviso de licencia en el paquete
# (AUD-005 de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_f88_el_paquete_gp_lleva_la_licencia_de_optuna():
    """F-88: los modulos de `gp/` traducian partes de Optuna, que es MIT, y su aviso de copyright y
    el texto del permiso tenian que viajar con el paquete. Desde el 4 dic 2026 no queda codigo
    traducido: el GP es propio (GP2, D1 de `metagen-auditoria/mediciones/gp2/SPEC.md`) y todo el
    paquete es GPL. Lo que este test protege ahora es que el aviso no se quede sin el codigo que lo
    exigia, ni el codigo sin aviso: ningun modulo de `gp/` dice traducir Optuna, no hay aviso MIT
    ni `licenses/Optuna-MIT.txt`, y cada modulo lleva la cabecera GPL."""
    import metagen.metaheuristics.gp as gp

    carpeta = pathlib.Path(gp.__file__).parent
    for modulo in sorted(carpeta.glob("*.py")):
        texto = modulo.read_text(encoding="utf-8")
        assert "GNU General Public License" in texto, modulo.name
        assert "Preferred Networks" not in texto and "MIT License" not in texto, modulo.name
        assert "translate" not in texto.lower() or "optuna" not in texto.lower(), modulo.name
    assert not (_raiz_del_repo() / "licenses" / "Optuna-MIT.txt").exists()


# --------------------------------------------------------------------------------
# F-84: la cache `_points` de GaussianProcessSearch entraba en el checkpoint y en la
# descripcion de la configuracion (AUD-001 de la auditoria cientifica del 30 de noviembre
# de 2026).
# --------------------------------------------------------------------------------

def test_f84_gp_continua_desde_el_checkpoint_de_un_segundo_run(tmp_path):
    """F-84: `_reset_run_state` describe la configuracion antes de que GaussianProcessSearch
    vacie su cache `_points`, que no estaba en `_NOT_CHECKPOINTED`. En un segundo `run()` del
    mismo objeto la descripcion llevaba la cache del primero, y un objeto nuevo con la misma
    configuracion rechazaba el checkpoint: «belongs to another run: _points differ»."""
    import pickle

    from metagen.metaheuristics import GaussianProcessSearch

    def dominio():
        d = Domain()
        d.define_real("x", -5.0, 5.0)
        d.define_real("y", -5.0, 5.0)
        return d

    def fitness(solucion):
        return solucion["x"] ** 2 + solucion["y"] ** 2

    ruta = str(tmp_path / "gp.ckpt")
    parametros = dict(max_iterations=6, population_size=5, seed=1, checkpoint=ruta)
    primero = GaussianProcessSearch(dominio(), fitness, **parametros)
    primero.run()
    assert not os.path.exists(ruta)  # una ejecucion que termina borra su checkpoint
    llamadas = []

    def se_corta(solucion):
        llamadas.append(1)
        if len(llamadas) == 8:
            primero.request_stop()
        return fitness(solucion)

    primero.fitness_function = se_corta
    primero.run()
    with open(ruta, "rb") as fichero:
        assert "_points" not in pickle.load(fichero)["algorithm"]
    reanudado = GaussianProcessSearch(dominio(), fitness, **parametros).run()
    sin_pausa = GaussianProcessSearch(dominio(), fitness, max_iterations=6, population_size=5, seed=1).run()
    assert reanudado.get_fitness() == sin_pausa.get_fitness()


# --------------------------------------------------------------------------------
# F-85: GaussianProcessSearch iba de 8 a 54 veces mas lento sin threadpoolctl, que el
# paquete no declaraba (AUD-002 de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_f85_threadpoolctl_es_una_dependencia_del_paquete():
    """F-85: `_one_blas_thread` limitaba el BLAS a un hilo con `threadpoolctl` y, si no estaba,
    seguia sin avisar en el camino lento: mismo resultado, entre 8 y 54 veces mas tiempo. No
    estaba en `dependencies` ni en ningun extra; solo llegaba con scikit-learn. Ahora es una
    dependencia, y el job `minimum` del CI la instala en su cota inferior."""
    dependencias = _pyproject()["project"]["dependencies"]
    assert any(re.match(r"threadpoolctl\s*>=", dependencia) for dependencia in dependencias)
    cota = next(dependencia for dependencia in dependencias if dependencia.startswith("threadpoolctl"))
    minimas = (_raiz_del_repo() / "constraints" / "minimum.txt").read_text()
    assert f"threadpoolctl=={cota.split('>=')[1].strip()}" in minimas.splitlines()


# --------------------------------------------------------------------------------
# F-86: GaussianProcessSearch calculaba que dimensiones estan activas recorriendo en Python
# todas las dimensiones en cada evaluacion de la adquisicion (AUD-003 de la auditoria
# cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_f86_la_busqueda_local_de_gp_no_recalcula_la_actividad_en_cada_evaluacion(monkeypatch):
    """F-86: cada evaluacion de la adquisicion pasaba por `Layout.active`, que recorria en Python
    las 291 dimensiones del dominio completo de los tests: el 72 % del tiempo de una busqueda.
    La actividad de un punto solo depende de las dimensiones que la deciden, asi que la busqueda
    local la calcula una vez por punto. Desde el 4 dic 2026 (GP2) el paso numerico la calcula una
    vez antes de L-BFGS-B, y ninguna de las evaluaciones de L-BFGS-B la vuelve a calcular."""
    from conftest import build_full_domain

    from metagen.metaheuristics import GaussianProcessSearch
    from metagen.metaheuristics.gp import acquisition, encoding

    cuentas = {"activa_dentro": 0, "evaluacion_dentro": 0, "optimizaciones": 0}
    dentro = [False]
    activa, evalua, minimiza = encoding.Layout.active, acquisition.log_ei, acquisition.minimize

    def activa_contada(self, *argumentos):
        if dentro[0]:
            cuentas["activa_dentro"] += 1
        return activa(self, *argumentos)

    def evalua_contada(*argumentos, **opciones):
        if dentro[0]:
            cuentas["evaluacion_dentro"] += 1
        return evalua(*argumentos, **opciones)

    def minimiza_contada(*argumentos, **opciones):
        cuentas["optimizaciones"] += 1
        dentro[0] = True
        try:
            return minimiza(*argumentos, **opciones)
        finally:
            dentro[0] = False

    monkeypatch.setattr(encoding.Layout, "active", activa_contada)
    monkeypatch.setattr(acquisition, "log_ei", evalua_contada)
    monkeypatch.setattr(acquisition, "minimize", minimiza_contada)
    GaussianProcessSearch(build_full_domain(), lambda solucion: len(repr(solucion)) % 97 / 97.0,
                          population_size=4, max_iterations=2, seed=0).run()
    assert cuentas["optimizaciones"] > 0 and cuentas["evaluacion_dentro"] > cuentas["optimizaciones"], cuentas
    assert cuentas["activa_dentro"] == 0, cuentas


def test_f86_la_actividad_vectorizada_es_la_de_cada_dimension():
    """F-86: `Layout.active` comprueba cada requisito distinto una vez y combina; da lo mismo que
    la definicion, dimension a dimension (condiciones, longitudes y estructuras anidadas). Desde el
    4 dic 2026 (GP2), con la codificacion en dos bloques: la referencia comprueba cada requisito de
    cada coordenada punto a punto, decodificando el controlador con su hoja."""
    import numpy as np
    from conftest import build_full_domain

    from metagen.metaheuristics.gp.encoding import build_layout

    def cumple(requisito, xn, xc):
        if requisito.kind == "cat":
            return int(xc[requisito.slot]) in requisito.allowed
        valor = requisito.leaf.decode(float(xn[requisito.slot]))
        if requisito.kind == "int":
            return int(round(valor)) in requisito.allowed
        return valor > requisito.position + 0.5

    def por_coordenada(disposicion, xn, xc):
        numericas = np.array([[all(cumple(r, xn[i], xc[i]) for r in hoja.requires) for hoja in disposicion.numeric]
                              for i in range(len(xn))], dtype=bool).reshape(len(xn), disposicion.d_x)
        categoricas = np.array([[all(cumple(r, xn[i], xc[i]) for r in hoja.requires)
                                 for hoja in disposicion.categorical]
                                for i in range(len(xn))], dtype=bool).reshape(len(xn), disposicion.d_h)
        return numericas, categoricas

    condicional = Domain()
    condicional.define_categorical("modo", ["a", "b", "c"])
    condicional.define_integer("k", 0, 5)
    condicional.define_dynamic_structure("v", 1, 4)
    condicional.set_structure_to_integer("v", 0, 3)
    condicional.define_real("r", 0.0, 1.0)
    condicional.set_condition("r", "modo", ["b", "c"])
    condicional.define_real("q", 0.0, 1.0)
    condicional.set_condition("q", "k", [1, 3])
    generador = np.random.default_rng(0)
    for dominio in (build_full_domain(), condicional):
        disposicion = build_layout(dominio)
        for _ in range(30):
            xn = generador.random((8, disposicion.d_x))
            xc = np.stack([generador.integers(0, hoja.absent + 1, 8) for hoja in disposicion.categorical], axis=1) \
                if disposicion.d_h else np.zeros((8, 0), dtype=np.int64)
            numericas, categoricas = disposicion.active(xn, xc)
            esperadas = por_coordenada(disposicion, xn, xc)
            assert (numericas == esperadas[0]).all() and (categoricas == esperadas[1]).all()


# --------------------------------------------------------------------------------
# F-89: los dos cuadernos del benchmark del articulo no se ejecutaban enteros por tres
# celdas de prueba sueltas al final (AUD-006 de la auditoria cientifica del 30 de
# noviembre de 2026).
# --------------------------------------------------------------------------------

@pytest.mark.parametrize("cuaderno", ["experimentation.ipynb", "experimentation_ml.ipynb"])
def test_f89_los_cuadernos_del_benchmark_no_usan_nombres_sin_definir(cuaderno):
    """F-89: detras de las celdas que dan las tablas y figuras quedaban tres celdas de prueba:
    `np.roll` sin `shift` (TypeError) y `moving_average`, que no estaba definida en ningun sitio
    (NameError), asi que «ejecutar todo» se paraba. Los cuadernos necesitan Optuna e Hyperopt y
    escriben ficheros, asi que no se ejecutan aqui: se leen."""
    import ast
    import builtins
    import json
    import symtable

    celdas = json.loads((_raiz_del_repo() / "benchmark" / cuaderno).read_text(encoding="utf-8"))["cells"]
    codigo = "\n\n".join("".join(celda["source"]) for celda in celdas if celda["cell_type"] == "code")
    tabla = symtable.symtable(codigo, cuaderno, "exec")
    definidos = {simbolo.get_name() for simbolo in tabla.get_symbols()
                 if simbolo.is_assigned() or simbolo.is_imported()} | set(dir(builtins))

    def sin_definir(tabla):
        for simbolo in tabla.get_symbols():
            leido_de_fuera = simbolo.is_global() or tabla.get_type() == "module"
            if simbolo.is_referenced() and leido_de_fuera and simbolo.get_name() not in definidos:
                yield simbolo.get_name()
        for hija in tabla.get_children():
            yield from sin_definir(hija)

    assert sorted(set(sin_definir(tabla))) == []
    sin_shift = [nodo.lineno for nodo in ast.walk(ast.parse(codigo))
                 if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)
                 and nodo.func.attr == "roll" and len(nodo.args) + len(nodo.keywords) < 2]
    assert sin_shift == []


# --------------------------------------------------------------------------------
# P-13: la varianza posterior del proceso gaussiano se recortaba a cero pero su gradiente no
# (AUD-009 de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_p13_donde_la_varianza_se_recorta_su_gradiente_es_cero():
    """P-13: `posterior` recorta a cero una varianza que el redondeo deja negativa, pero devolvia
    el gradiente de la varianza sin recortar, que la adquisicion dividia por 2e-12. No se ha visto
    pasar con el codigo del paquete, asi que el test fuerza el caso: con la Cholesky a la mitad, la
    varianza sale negativa en los puntos observados. Desde el 4 dic 2026, con el proceso de GP2."""
    import numpy as np

    from metagen.metaheuristics.gp.model import fit

    generador = np.random.default_rng(0)
    X = generador.random((8, 2))
    y = np.sin(3.0 * X).sum(axis=1)
    y = (y - y.mean()) / y.std()
    proceso = fit(X, np.zeros((8, 0), dtype=np.int64), y, np.zeros(0, dtype=np.int64), True)
    proceso.cholesky = proceso.cholesky * 0.5
    _, varianza, _, gradiente = proceso.posterior(X, np.zeros((8, 0), dtype=np.int64), gradient=True)
    recortada = varianza == 0.0
    assert recortada.any()
    assert (gradiente[recortada] == 0.0).all()


# --------------------------------------------------------------------------------
# P-15: docstrings vacias o que describian otra cosa (AUD-012 de la auditoria cientifica del
# 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_p15_las_docstrings_describen_lo_que_hace_cada_tipo():
    """P-15: los tipos de TPE tenian docstrings vacias o copiadas de otra clase («to a random
    category» en un entero), la de `Integer`, que se publica, hablaba de una variable categorica,
    y los parametros de `calculate_exploration_rate` se llamaban como lo que no reciben."""
    import inspect

    from metagen.framework.solution.types.integer import Integer
    from metagen.framework.solution.types.real import Real
    from metagen.metaheuristics.simulated_annealing.simulated_annealing import calculate_exploration_rate
    from metagen.metaheuristics.tpe.tpe_tools import TPECategorical, TPEInteger, TPEReal

    for objeto in (TPEInteger, TPEReal, TPECategorical, TPEInteger.resample, TPEReal.resample,
                   TPECategorical.resample):
        assert (inspect.getdoc(objeto) or "").strip(), objeto
    assert "categor" not in inspect.getdoc(TPEInteger).lower()
    assert "categor" not in inspect.getdoc(TPEInteger.resample).lower()
    assert "categorical" not in inspect.getdoc(Integer.__init__)
    # La de `Real`, que tambien se publica, decia lo mismo; el auditor no la vio.
    assert "categorical" not in inspect.getdoc(Real.__init__)
    # Y la de `Structure` decia «The Real class» (encontrada al documentar OF-14, 1 dic 2026).
    from metagen.framework.solution.types.structure import Structure
    assert inspect.getdoc(Structure.__init__).startswith("The Structure class")
    assert list(inspect.signature(calculate_exploration_rate).parameters) == [
        "current_fitness", "neighbor_fitness", "temperature"]


# --------------------------------------------------------------------------------
# P-16: avisos menores de pylint y ruff (AUD-013 de la auditoria cientifica del 30 de
# noviembre de 2026).
# --------------------------------------------------------------------------------

def test_p16_todo_open_de_texto_del_paquete_dice_su_codificacion():
    """P-16: el historial de `_budget.py` y de TriGen se abria sin `encoding`, asi que dependia de
    la configuracion regional de la maquina. Hoy solo escribe ASCII (`json.dumps` lo escapa), pero
    un `open` de texto del paquete dice siempre su codificacion. El resto de P-16 (importaciones y
    variables sin usar) lo vigila `ruff --select F` en el CI."""
    import ast

    sin_codificacion = []
    for fichero in sorted((_raiz_del_repo() / "src" / "metagen").rglob("*.py")):
        for nodo in ast.walk(ast.parse(fichero.read_text(encoding="utf-8"))):
            if not (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "open"):
                continue
            modo = nodo.args[1] if len(nodo.args) > 1 else next(
                (clave.value for clave in nodo.keywords if clave.arg == "mode"), None)
            binario = isinstance(modo, ast.Constant) and "b" in str(modo.value)
            if not binario and not any(clave.arg == "encoding" for clave in nodo.keywords):
                sin_codificacion.append(f"{fichero.relative_to(_raiz_del_repo())}:{nodo.lineno}")
    assert sin_codificacion == []


# --------------------------------------------------------------------------------
# P-17: el analisis estatico del CI no miraba `test/`, `examples/` ni `benchmark/` (AUD-014
# de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_p17_el_job_lint_mira_los_tests_los_ejemplos_y_los_cuadernos():
    """P-17: `ruff check src --select F` dejaba fuera los tests, los ejemplos y los cuadernos del
    benchmark, donde estaban los 54 avisos que P-16 y F-89 limpiaron, entre ellos el nombre sin
    definir que paraba los cuadernos. Los cuadernos, material del articulo, se miran solo por
    nombres sin definir (decision de David, 30 nov)."""
    texto = (_raiz_del_repo() / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    lineas = texto.splitlines()
    inicio = next(i for i, linea in enumerate(lineas) if linea.rstrip() == "  lint:")
    fin = next((i for i in range(inicio + 1, len(lineas))
                if lineas[i].startswith("  ") and not lineas[i].startswith("   ")), len(lineas))
    ordenes = [linea.split("run:", 1)[1].strip() for linea in lineas[inicio:fin] if "run: ruff check" in linea]
    assert any(set("src test examples".split()) <= set(orden.split()) and orden.endswith("--select F")
               for orden in ordenes), ordenes
    assert any(orden.split()[2] == "benchmark" and "F821" in orden for orden in ordenes), ordenes


# --------------------------------------------------------------------------------
# A-15: en GaussianProcessSearch, un subconjunto de tamano fijo no se movia en la busqueda
# local de la adquisicion (AUD-015 de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_a15_la_busqueda_local_de_gp_mueve_un_subconjunto_de_tamano_fijo():
    """A-15: la busqueda local cambiaba un elemento cada vez; con `min_size == max_size` todo
    cambio altera el tamano y la adquisicion vale menos infinito, asi que el subconjunto salia
    solo del muestreo de Sobol. Con intercambios (un elemento sale y otro entra), la busqueda local
    mueve el subconjunto hacia el que mas puntua. La adquisicion de aqui puntua la cercania a un
    objetivo. Desde el 4 dic 2026 la busqueda es la de GP2: un vecino al azar por paso, que se
    acepta si mejora, y para tras tres pasos sin mejorar, asi que no llega al optimo; lo que se
    exige es lo que el hallazgo rompia: que la propuesta mejore a todos los candidatos de los que
    parten las busquedas locales, sin cambiar nunca el tamano."""
    import numpy as np

    from metagen.metaheuristics.gp.acquisition import Proposer, SearchOptions
    from metagen.metaheuristics.gp.encoding import build_layout

    dominio = Domain()
    dominio.define_subset("s", list(range(30)), 10, 10)
    disposicion = build_layout(dominio)
    objetivo = np.zeros(30, dtype=np.int64)
    objetivo[:10] = 1
    tamanos = []

    def cercania(xn, xc):
        tamanos.extend((xc == 1).sum(axis=1).tolist())
        return -np.abs(xc - objetivo).sum(axis=1).astype(float)

    centro = np.zeros(30, dtype=np.int64)
    centro[20:] = 1
    for semilla in range(5):
        def propositor():
            nuevo = Proposer(disposicion, None, 0.0, (np.zeros(0), centro), None, SearchOptions(),
                             np.random.default_rng(semilla))
            nuevo._score = cercania
            return nuevo

        _, candidatos = propositor().candidates()  # los mismos sorteos con los que empieza propose
        _, propuesto = propositor().propose(set())
        assert cercania(None, propuesto[None, :])[0] > cercania(None, candidatos).max()
    assert set(tamanos) == {10}


# --------------------------------------------------------------------------------
# A-14: en distribuido global, cada trozo ajustaba el proceso gaussiano con solo su parte del
# historial (AUD-008 de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_a14_gp_distribuido_global_propone_desde_todo_el_historial(ray_runtime, monkeypatch):
    """A-14: el reparto comun barajaba el historial y daba un trozo a cada CPU, y cada trabajador
    ajustaba su proceso con su trozo y con el mejor de ese trozo como umbral. Ahora el proceso
    principal ajusta uno con todo el historial y propone una solucion por trozo, con las
    anteriores tomadas al mejor valor visto; los trabajadores solo evaluan."""
    from metagen.metaheuristics import GaussianProcessSearch

    propuestas = []
    original = GaussianProcessSearch.propose_batch

    def espia(self, historial, cuantas):
        soluciones = original(self, historial, cuantas)
        propuestas.append((len(historial), [repr(solucion) for solucion in soluciones]))
        return soluciones

    monkeypatch.setattr(GaussianProcessSearch, "propose_batch", espia)

    def esfera(solucion):
        return solucion["x"] ** 2 + solucion["y"] ** 2

    dominio = Domain()
    dominio.define_real("x", -5.0, 5.0)
    dominio.define_real("y", -5.0, 5.0)
    busqueda = GaussianProcessSearch(dominio, esfera, population_size=6, max_iterations=3, distributed=True,
                                     seed=0)
    busqueda.run()
    assert [tamano for tamano, _ in propuestas] == [6, 8, 10]
    assert all(len(lote) == 2 and len(set(lote)) == 2 for _, lote in propuestas)
    assert busqueda.evaluations == 6 + 3 * 2


# --------------------------------------------------------------------------------
# A-13: KernelTPE puntuaba un entero o un real con paso con la densidad en el punto, no con
# la masa de su celda (AUD-016 de la auditoria cientifica del 30 de noviembre de 2026).
# --------------------------------------------------------------------------------

def test_a13_un_entero_mas_frecuente_entre_los_mejores_puntua_a_favor():
    """A-13: la anchura minima de los nucleos depende de cuantas observaciones tiene cada lado, asi
    que en un entero de rango corto con valores repetidos los nucleos de los peores eran mucho mas
    estrechos que el paso. Con un 60 % de los mejores en el 2 frente a un 40 % de los peores, el 2
    puntuaba en contra (log l/g = -0,95 con la densidad en el punto); con la masa de su celda, a
    favor."""
    from metagen.metaheuristics.tpe.kernel_tpe import _NumericModel

    mejores = [2] * 6 + [0] * 4
    peores = [2] * 16 + [0] * 24
    l = _NumericModel(0.0, 4.0, None, True, mejores, 1.0)
    g = _NumericModel(0.0, 4.0, None, True, peores, 1.0)
    assert l.log_density(2) - g.log_density(2) > 0.0
