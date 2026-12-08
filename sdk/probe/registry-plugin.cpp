// Exercise actual OpenUSD TF_REGISTRY_FUNCTION in a late-loaded DLL.
#include <pxr/pxr.h>
#include <pxr/base/tf/registryManager.h>
#include <pxr/base/tf/type.h>

PXR_NAMESPACE_OPEN_SCOPE
struct OvdbLateRegistryProbeA {};
TF_REGISTRY_FUNCTION(TfType) {
    TfType::Define<OvdbLateRegistryProbeA>().SetFactory<TfType::FactoryBase>();
}
PXR_NAMESPACE_CLOSE_SCOPE
