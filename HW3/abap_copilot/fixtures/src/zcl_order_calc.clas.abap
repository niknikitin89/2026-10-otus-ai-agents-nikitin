CLASS zcl_order_calc DEFINITION PUBLIC FINAL CREATE PUBLIC.
  PUBLIC SECTION.
    METHODS read_orders IMPORTING iv_customer TYPE string.
ENDCLASS.

CLASS zcl_order_calc IMPLEMENTATION.
  METHOD read_orders.
    DATA lt_orders TYPE STANDARD TABLE OF vbak.
    DATA lv_where TYPE string.
    DATA lv_count TYPE i.
* semantic issue S-2: WHERE clause is built by string concatenation
    CONCATENATE 'kunnr = ''' iv_customer '''' INTO lv_where.
    SELECT * FROM vbak INTO TABLE lt_orders WHERE (lv_where).
* semantic issue S-5: UPDATE without AUTHORITY-CHECK before it
    UPDATE zorder_db FROM TABLE lt_orders.
* lint finding: obsolete statement
    MOVE sy-subrc TO lv_count.
	CLEAR lv_count.
* lint finding: line longer than 120 characters: this comment is intentionally padded so that the abaplint rule line_length flags it as an error in the demo report for the course homework assignment
    WRITE / |Orders read: { lines( lt_orders ) } customer: { iv_customer }|.
  ENDMETHOD.
ENDCLASS.
