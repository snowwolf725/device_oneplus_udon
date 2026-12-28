#
# Copyright (C) 2023-2026 The LineageOS / OrangeFox Recovery Project
#
# SPDX-License-Identifier: Apache-2.0
#

$(call inherit-product, $(SRC_TARGET_DIR)/product/languages_full.mk)

# Dynamic partitions
PRODUCT_USE_DYNAMIC_PARTITIONS := true

# Bundled prebuilt magiskboot uses 4K page alignment; skip Android 16 16K ELF check
PRODUCT_CHECK_PREBUILT_MAX_PAGE_SIZE := false

PRODUCT_PACKAGES += \
    qcom_decrypt \
    qcom_decrypt_fbe \
    set_permissive \
    resetprop \
    fastbootd

PRODUCT_SOONG_NAMESPACES += \
    $(LOCAL_PATH)

PRODUCT_PACKAGES += \
    bash \
    nano \
    tar \
    sed \
    lptools \
    toolbox \
    toybox
PRODUCT_SYSTEM_DEFAULT_PROPERTIES += ro.logd.kernel=false
