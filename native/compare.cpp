#include "core.hpp"
#include <cmath>
#include <algorithm>
#include <stdexcept>

namespace ovdb {
namespace {
using json = nlohmann::json;
struct Stats {
    double maximum=0, sum=0, squares=0;
    uint64_t count=0;
    void add(double a, double b, uint64_t n) {
        if (!std::isfinite(a) || !std::isfinite(b))
            throw std::runtime_error("Cannot compare nonfinite values");
        double err=std::abs(a-b);
        maximum=std::max(maximum,err);
        sum+=err*double(n);
        squares+=err*err*double(n);
        count+=n;
    }
    void add(const openvdb::Vec3s& a, const openvdb::Vec3s& b, uint64_t n) {
        for (int k=0;k<3;++k) add(double(a[k]),double(b[k]),n);
    }
    json report() const {
        return {{"max_abs",maximum},{"mae",count?sum/count:0.0},
                {"rmse",count?std::sqrt(squares/count):0.0},{"component_count",count}};
    }
};
template<typename GridT>
json measure(const openvdb::GridBase& a, const openvdb::GridBase& b) {
    const auto& x=static_cast<const GridT&>(a);
    const auto& y=static_cast<const GridT&>(b);
    // Rewrites are expected to preserve the exact tree layout. Fail visibly on
    // topology changes rather than comparing only overlapping active voxels.
    Stats active, inactive, background;
    background.add(x.background(),y.background(),1);
    auto i=x.tree().cbeginValueAll(), j=y.tree().cbeginValueAll();
    for (;i && j;++i,++j) {
        if (i.getCoord()!=j.getCoord() || i.getDepth()!=j.getDepth() ||
            i.isValueOn()!=j.isValueOn() || i.getVoxelCount()!=j.getVoxelCount())
            throw std::runtime_error("Stored topology differs in grid "+a.getName());
        auto& stats=i.isValueOn()?active:inactive;
        stats.add(i.getValue(),j.getValue(),i.getVoxelCount());
    }
    if (i || j) throw std::runtime_error("Tree size differs in grid "+a.getName());
    return {{"active",active.report()},{"inactive",inactive.report()},{"background",background.report()}};
}
}
nlohmann::json compare(const fs::path& source,const fs::path& target) {
    auto a=load(source), b=load(target);
    if (a.grids->size()!=b.grids->size()) throw std::runtime_error("Grid counts differ");
    json result=json::array();
    // File order and names must agree; repeated names are not collapsed.
    for (size_t i=0;i<a.grids->size();++i) {
        const auto& x=*(*a.grids)[i]; const auto& y=*(*b.grids)[i];
        if (x.getName()!=y.getName() || x.type()!=y.type() ||
            x.getGridClass()!=y.getGridClass() || x.getVectorType()!=y.getVectorType() ||
            x.transform()!=y.transform() || x.activeVoxelCount()!=y.activeVoxelCount())
            throw std::runtime_error("Grid identity/transform/active count mismatch");
        json r;
        if (x.isType<openvdb::FloatGrid>()) r=measure<openvdb::FloatGrid>(x,y);
        else if (x.isType<openvdb::Vec3SGrid>()) r=measure<openvdb::Vec3SGrid>(x,y);
        else if (x.isType<openvdb::Int32Grid>()) r=measure<openvdb::Int32Grid>(x,y);
        else if (x.isType<openvdb::DoubleGrid>()) r=measure<openvdb::DoubleGrid>(x,y);
        else r={{"unsupported",true}};
        r["name"]=x.getName(); r["type"]=x.type(); result.push_back(r);
    }
    return {{"schema",1},{"grids",result}};
}
void fixture(const fs::path& path) {
    using namespace openvdb;
    auto d=FloatGrid::create(0.f);
    d->setName("density"); d->setGridClass(GRID_FOG_VOLUME);
    d->setTransform(math::Transform::createLinearTransform(0.05));
    auto t=FloatGrid::create(0.f);
    t->setName("temperature"); t->setTransform(d->transform().copy());
    auto da=d->getAccessor(), ta=t->getAccessor();
    for (int z=-32;z<=32;++z) for(int y=-32;y<=32;++y) for(int x=-32;x<=32;++x) {
        double r=std::sqrt(x*x+y*y+z*z)/30.0;
        if (r>=1) continue;
        float val=float((1-r)*(0.75+0.25*std::sin(x*.5+y*.4+z*.2)));
        da.setValue(Coord(x,y,z),val);
        ta.setValue(Coord(x,y,z),val*1000.f);
    }
    auto grids=std::make_shared<GridPtrVec>(); grids->push_back(d); grids->push_back(t);
    write(path,{grids,std::make_shared<MetaMap>()},"none");
}
}
