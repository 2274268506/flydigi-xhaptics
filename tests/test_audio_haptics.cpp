// SPDX-License-Identifier: GPL-3.0-or-later
// Offline impulse response only. No audio, device, or streaming APIs.
#include <algorithm>
#include "AudioHaptics.h"
#include <cassert>
#include <cstdio>
#include <complex>
#include <limits>
#include <vector>
using namespace xhaptics_feedback;
int main(){
    AudioHaptics a;
    std::vector<float> data(48000*2);
    data[0]=1; data[1]=std::numeric_limits<float>::quiet_NaN();
    std::vector<double> response;
    auto record=[&](double l,double r){assert(std::isfinite(l) && r==0);response.push_back(l);};
    a.process(data.data(),113,2,record);
    a.process(data.data()+226,48000-113,2,record);
    assert(response.size()==1000);
    auto mag=[&](int hz) {
        std::complex<double> sum=0;
        for(int n=0;n<1000;n++)sum+=response[n]*std::polar(1., -6.283185307179586*hz*n/1000);
        return std::abs(sum)*48;
    };
    for(int hz:{0,10,60,100,190,300,450})printf("%d Hz %.6f\n",hz,mag(hz));
    assert(mag(100)>.8 && mag(450)<.1 && mag(0)<.01);
    for(int channels:{6,8}){
        AudioHaptics filter;
        std::vector<int16_t> input(channels*480);
        input[3]=32767;
        int n=0; double peak=0;
        filter.process(input.data(),480,channels,[&](double l,double r){++n;assert(l==r);peak=std::max(peak,std::abs(l));});
        assert(n==10 && peak>0);
    }
}
