// Verify the actual OpenUSD shared-library settings-map ABI before building Cycles.
// This is an ABI probe, not a renderer or a replacement for the real CPU render gate.
#include <pxr/imaging/hd/renderDelegate.h>
#include <pxr/base/tf/token.h>
#include <pxr/base/vt/value.h>
#include <cstdio>

#if defined(__linux__) && !defined(ARCH_HAS_GNU_STL_EXTENSIONS)
#error "The prebuilt Linux GCC OpenUSD SDK requires the GNU STL public ABI"
#endif

PXR_NAMESPACE_USING_DIRECTIVE

class SettingsProbe final : public HdRenderDelegate {
public:
    explicit SettingsProbe(const HdRenderSettingsMap& settings)
        : HdRenderDelegate(settings) {}
    const TfTokenVector& GetSupportedRprimTypes() const override { return empty; }
    const TfTokenVector& GetSupportedSprimTypes() const override { return empty; }
    const TfTokenVector& GetSupportedBprimTypes() const override { return empty; }
    HdResourceRegistrySharedPtr GetResourceRegistry() const override { return {}; }
    HdRenderPassSharedPtr CreateRenderPass(HdRenderIndex*, const HdRprimCollection&) override { return {}; }
    HdInstancer* CreateInstancer(HdSceneDelegate*, const SdfPath&) override { return nullptr; }
    void DestroyInstancer(HdInstancer*) override {}
    HdRprim* CreateRprim(const TfToken&, const SdfPath&) override { return nullptr; }
    void DestroyRprim(HdRprim*) override {}
    HdSprim* CreateSprim(const TfToken&, const SdfPath&) override { return nullptr; }
    HdSprim* CreateFallbackSprim(const TfToken&) override { return nullptr; }
    void DestroySprim(HdSprim*) override {}
    HdBprim* CreateBprim(const TfToken&, const SdfPath&) override { return nullptr; }
    HdBprim* CreateFallbackBprim(const TfToken&) override { return nullptr; }
    void DestroyBprim(HdBprim*) override {}
    void CommitResources(HdChangeTracker*) override {}

    int local_value(const TfToken& key) const {
        const auto it = _settingsMap.find(key);
        return it == _settingsMap.end() ? -1 : it->second.GetWithDefault<int>(-1);
    }
private:
    TfTokenVector empty;
};

int main() {
    const TfToken original("optimizevdb:abi:original");
    const TfToken written("optimizevdb:abi:written");
    HdRenderSettingsMap map;
    map[original] = VtValue(123);
    SettingsProbe probe(map); // copies consumer map in the actual USD library
    if (probe.HdRenderDelegate::GetRenderSetting(original).GetWithDefault<int>(-1) != 123 ||
        probe.local_value(original) != 123) return 1;
    probe.HdRenderDelegate::SetRenderSetting(written, VtValue(456));
    if (probe.local_value(written) != 456 ||
        probe.HdRenderDelegate::GetRenderSetting(written).GetWithDefault<int>(-1) != 456) return 2;
    std::printf("OVDB_USD_SETTINGS_ABI_OK sizeof(HdRenderSettingsMap)=%zu\n", sizeof(map));
    return 0;
}
