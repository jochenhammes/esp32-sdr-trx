idf_component_register(SRCS "tx.c" INCLUDE_DIRS "." "../../firmware/protocol" PRIV_REQUIRES heap esp_phy esp_hw_support hal)

if(ESP32_PROBE) # idf.py -B build-probe -DESP32_PROBE=1: the research build, see probe.h
    target_compile_definitions(${COMPONENT_LIB} PRIVATE ESP32_PROBE=1)
endif()
