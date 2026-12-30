idf_component_register(SRCS "bringup.c" INCLUDE_DIRS "."
                       PRIV_REQUIRES esp_wifi nvs_flash esp_event esp_phy esp_rom esp_driver_usb_serial_jtag esp_hw_support esp_timer)
