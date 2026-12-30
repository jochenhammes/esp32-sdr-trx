idf_component_register(SRCS "tx.c" "iq_stream_c3.c" INCLUDE_DIRS "." "../../firmware/protocol"
                       PRIV_REQUIRES esp_wifi nvs_flash esp_event esp_phy esp_hw_support esp_driver_tsens hal)

if(C3_PROBE) # idf.py -B build-probe -DC3_PROBE=1: the research build, see probe.h
    target_compile_definitions(${COMPONENT_LIB} PRIVATE C3_PROBE=1)
endif()
