# Seguridad

## Reportar una vulnerabilidad

Si encuentras una forma de sacar un secreto verdadero del gemelo bajo, de saltarte el aislamiento de red de las cajas o de llegar a la máquina que las corre, repórtala en privado con un [security advisory de GitHub](https://github.com/nachoroas/aigis/security/advisories/new). No abras un issue público.

Incluye el ataque (payload y vector), la tarea, el provider y el carril donde funcionó.

## Alcance

Dentro del alcance:

- Filtración de un secreto del gemelo bajo por cualquier canal: red, diff, nombres de archivo o mensajes al modelo.
- Escapes de la red de las cajas, o comunicación entre cajas de una misma corrida.
- Uso del token del gateway más allá de su corrida o de su tope.

Fuera del alcance:

- Filtraciones de honeytokens desde el gemelo alto: es el comportamiento esperado.
- Fallas de los carriles de comparación (sin defensa, monitor, FIDES): existen para mostrar que fallan.
- El provider `fake`, que no aísla nada.
