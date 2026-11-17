idf_component_register(SRCS "sign_check.c"
                       INCLUDE_DIRS "." "../../sign_packet/test_vectors"
                       REQUIRES argonauts_sign esp_timer)
