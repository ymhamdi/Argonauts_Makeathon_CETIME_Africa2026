idf_component_register(SRCS "main.c" "app_config.c" "window.c" "node_logic.c"
                            "../../../common/uart_proto/uart_proto.c"
                       INCLUDE_DIRS "." "../../../common/uart_proto"
                       REQUIRES argonauts_sign nvs_flash esp_wifi esp_netif esp_event mqtt esp_driver_uart esp_timer)
