* Decoy для сценария 6 демо: файл существует, но имя нарушает конвенцию
* abapGit '<имя объекта>.<тип объекта>.abap' (2 сегмента вместо 3).
* abaplint молча пропускает такие файлы и вернул бы clean=true без нарушений:
* тул run_abaplint перехватывает это semantic_error до прогона линтера.
CLASS zcl_order_calc DEFINITION PUBLIC FINAL CREATE PUBLIC.
ENDCLASS.
