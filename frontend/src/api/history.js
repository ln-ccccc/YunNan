import {request} from  "@/api/request.js"

export function historyGetPage(page,limit,type,projectId){
    return request({
        method:'GET',
        url:'/api/history/list',
        silent: type === '光谱指数计算',
        params:{
            page:page,
            limit:limit,
            type:type,
            ...(projectId ? { project_id: projectId } : {})
        }
    })
}

// 光谱历史的逐矿明细：记录里只存摘要，展开时按记录编号读取；silent 免去全屏加载
export function historySpectralStats(recordId){
    return request({
        method:'GET',
        url:`/api/history/spectral_stats/${recordId}`,
        silent:true
    })
}

export function historyDeleteOne(id){
    return request({
        method:'DELETE',
        url:'/api/history/removeOne',
        data:{ id }
    })
}

export function flashHistoryGetPage(page, limit, projectId){
    return request({
        method:'GET',
        url:'/api/analysis/kml_roi_history',
        params:{
            page,
            limit,
            ...(projectId ? { project_id: projectId } : {})
        }
    })
}

export function flashHistoryDeleteOne(record_id){
    return request({
        method:'DELETE',
        url:'/api/analysis/kml_roi_history/item',
        data:{ record_id }
    })
}

export function flashHistoryClear(){
    return request({
        method:'DELETE',
        url:'/api/analysis/kml_roi_history/clear'
    })
}
