// SPDX-License-Identifier: GPL-3.0-or-later
// Opaque, input-transparent, explicitly tagged measurement surface. One RGB per line.
#define _GNU_SOURCE
#include <wayland-client.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#ifndef SYS_memfd_create
#if defined(__x86_64__)
#define SYS_memfd_create 319
#else
#error "Need newer kernel headers for memfd_create"
#endif
#endif
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <math.h>
#include <string.h>
#include "color.h"
#include "idle.h"
#include "layer.h"

static struct wl_display *display;
static struct wl_compositor *compositor;
static struct wl_shm *shm;
static struct wl_output *target;
static struct zwlr_layer_shell_v1 *shell;
static struct wp_color_manager_v1 *cm;
static struct zwp_idle_inhibit_manager_v1 *idle;
static int configured, ready, presented, has16;
static const char *wanted;
static void fatal(const char *message) { fprintf(stderr, "%s\n", message); exit(1); }
static void name(void *d, struct wl_output *o, const char *s) {
    if (!strcmp(wanted,s)) target=o;
}
static void geo(void*d, struct wl_output*o, int x,int y,int w,int h,int s,const char*m,const char*n,int t){}
static void mode(void*d,struct wl_output*o,uint32_t a,int b,int c,int e){}
static void done(void*d,struct wl_output*o){}
static void scale(void*d,struct wl_output*o,int s){}
static void desc(void*d,struct wl_output*o,const char*s){}
static const struct wl_output_listener outputs={geo,mode,done,scale,name,desc};
static void format(void*d,struct wl_shm*s,uint32_t fmt) { if(fmt==WL_SHM_FORMAT_XBGR16161616) has16=1; }
static const struct wl_shm_listener formats={format};
static void bind_global(void*d,struct wl_registry*r,uint32_t id,const char*s,uint32_t v) {
#define GET(obj,iface,n) if(!strcmp(s,iface##_interface.name) && v>=n) obj=wl_registry_bind(r,id,&iface##_interface,n)
    GET(compositor,wl_compositor,4);
    GET(shell,zwlr_layer_shell_v1,1);
    GET(cm,wp_color_manager_v1,1);
    GET(idle,zwp_idle_inhibit_manager_v1,1);
    GET(shm,wl_shm,1);
    if (!strcmp(s,"wl_shm")) wl_shm_add_listener(shm,&formats,NULL);
    if (!strcmp(s,"wl_output") && v>=4) {
        struct wl_output *o=wl_registry_bind(r,id,&wl_output_interface,4);
        wl_output_add_listener(o,&outputs,NULL);
    }
}
static void gone(void*d,struct wl_registry*r,uint32_t id){}
static const struct wl_registry_listener globals={bind_global,gone};
static void configure(void*d,struct zwlr_layer_surface_v1*l,uint32_t serial,uint32_t w,uint32_t h){
    zwlr_layer_surface_v1_ack_configure(l,serial); configured=1;
}
static void closed(void*d,struct zwlr_layer_surface_v1*l){fatal("Measurement surface closed");}
static const struct zwlr_layer_surface_v1_listener layout={configure,closed};
static void failed(void*d,struct wp_image_description_v1*i,uint32_t code,const char*s){fatal(s);}
static void accepted(void*d,struct wp_image_description_v1*i,uint32_t id){ready=1;}
static const struct wp_image_description_v1_listener images={failed,accepted};
static void frame(void*d,struct wl_callback*c,uint32_t t){wl_callback_destroy(c);presented=1;}
static const struct wl_callback_listener frames={frame};
static void wait_for(int *flag){
    while(!*flag) if(wl_display_dispatch(display)<0) fatal("Wayland connection lost");
}
static struct wl_buffer *solid(int size,const double rgb[3]){
    size_t len=(size_t)size*size*8;
    int fd=syscall(SYS_memfd_create,"hdr-patch",1U);
    if(fd<0 || ftruncate(fd,len)) fatal("No memory for patch");
    uint16_t *p=mmap(NULL,len,PROT_WRITE,MAP_SHARED,fd,0);
    if(p==MAP_FAILED) fatal("Could not map patch");
    for(int j=0;j<3;j++){
        if(!isfinite(rgb[j]) || rgb[j]<0 || rgb[j]>1) fatal("Invalid RGB");
        p[j]=lround(rgb[j]*65535);
    }
    p[3]=65535;
    for(int i=1;i<size*size;i++) memcpy(p+i*4,p,8);
    munmap(p,len);
    struct wl_shm_pool *pool=wl_shm_create_pool(shm,fd,len);
    struct wl_buffer *b=wl_shm_pool_create_buffer(pool,0,size,size,size*8,WL_SHM_FORMAT_XBGR16161616);
    wl_shm_pool_destroy(pool);
    close(fd);
    return b;
}
int main(int argc,char **argv){
    if(argc!=5) fatal("patch OUTPUT SIZE pq|gamma22|sdr PEAK");
    wanted=argv[1];
    int size=atoi(argv[2]),peak=atoi(argv[4]);
    if(size<64 || size>2048 || peak<40 || peak>10000) fatal("Invalid size or peak");
    display=wl_display_connect(NULL);
    if(!display) fatal("Connect to a KDE Wayland session first");
    struct wl_registry *r=wl_display_get_registry(display);
    wl_registry_add_listener(r,&globals,NULL);
    wl_display_roundtrip(display);
    wl_display_roundtrip(display);
    if(!target || !cm || !shell || !compositor || !shm || !has16) fatal("Missing output, color management, layer shell or XB48 support");
    struct wl_surface *s=wl_compositor_create_surface(compositor);
    struct wl_region *empty=wl_compositor_create_region(compositor);
    wl_surface_set_input_region(s,empty); wl_region_destroy(empty);
    struct zwlr_layer_surface_v1 *l=zwlr_layer_shell_v1_get_layer_surface(shell,s,target,ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY,"hdr-calibration");
    zwlr_layer_surface_v1_add_listener(l,&layout,NULL);
    zwlr_layer_surface_v1_set_size(l,size,size);
    zwlr_layer_surface_v1_set_exclusive_zone(l,-1);
    if(idle) zwp_idle_inhibit_manager_v1_create_inhibitor(idle,s);
    if(strcmp(argv[3],"sdr")){
        int pq=!strcmp(argv[3],"pq");
        if(!pq && strcmp(argv[3],"gamma22")) fatal("Unknown encoding");
        struct wp_image_description_creator_params_v1 *p=wp_color_manager_v1_create_parametric_creator(cm);
        wp_image_description_creator_params_v1_set_primaries_named(p,WP_COLOR_MANAGER_V1_PRIMARIES_BT2020);
        wp_image_description_creator_params_v1_set_tf_named(p,pq?WP_COLOR_MANAGER_V1_TRANSFER_FUNCTION_ST2084_PQ:WP_COLOR_MANAGER_V1_TRANSFER_FUNCTION_GAMMA22);
        wp_image_description_creator_params_v1_set_luminances(p,0,pq?10000:peak,pq?203:peak);
        struct wp_image_description_v1 *im=wp_image_description_creator_params_v1_create(p);
        wp_image_description_v1_add_listener(im,&images,NULL);
        wait_for(&ready);
        struct wp_color_management_surface_v1 *c=wp_color_manager_v1_get_surface(cm,s);
        wp_color_management_surface_v1_set_image_description(c,im,WP_COLOR_MANAGER_V1_RENDER_INTENT_ABSOLUTE);
        wp_image_description_v1_destroy(im);
    }
    wl_surface_commit(s); wait_for(&configured);
    puts("READY"); fflush(stdout);
    double rgb[3];
    while(scanf("%lf%lf%lf",&rgb[0],&rgb[1],&rgb[2])==3){
        struct wl_buffer *b=solid(size,rgb);
        presented=0;
        wl_surface_attach(s,b,0,0);
        wl_surface_damage_buffer(s,0,0,size,size);
        wl_callback_add_listener(wl_surface_frame(s),&frames,NULL);
        wl_surface_commit(s);
        wait_for(&presented);
        wl_buffer_destroy(b);
        puts("FRAME"); fflush(stdout);
    }
    wl_display_disconnect(display);
    return 0;
}
