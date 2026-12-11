MOD = k10jpeg
ARCH = xtensawin
SRC = module.c
SRC_O = $(BUILD)/module.o $(BUILD)/encoder.o $(BUILD)/jpge.o

include $(MPY_DIR)/py/dynruntime.mk

$(BUILD)/upstream.stamp: prepare_upstream.py $(ESP_CAMERA_DIR)/conversions/jpge.cpp $(ESP_CAMERA_DIR)/conversions/private_include/jpge.h | $(BUILD)/
	$(PYTHON) prepare_upstream.py "$(ESP_CAMERA_DIR)" "$(BUILD)"
	touch $@

JPEG_OPT ?= -Os
JPEG_CXXFLAGS = $(CFLAGS_ARCH) $(JPEG_OPT) -fno-exceptions -fno-rtti -fno-builtin -Wall -Wextra -I$(BUILD)

$(BUILD)/encoder.o: encoder.cpp $(BUILD)/upstream.stamp Makefile
	$(CROSS)g++ $(JPEG_CXXFLAGS) -c $< -o $@

$(BUILD)/jpge.o: $(BUILD)/upstream.stamp Makefile
	$(CROSS)g++ $(JPEG_CXXFLAGS) -c $(BUILD)/jpge.cpp -o $@
