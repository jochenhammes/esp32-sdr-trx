idf_component_register(SRCS "tx.c" INCLUDE_DIRS "." "../../firmware/protocol"
                       PRIV_REQUIRES esp_wifi nvs_flash esp_event esp_phy esp_hw_support esp_driver_tsens hal)
