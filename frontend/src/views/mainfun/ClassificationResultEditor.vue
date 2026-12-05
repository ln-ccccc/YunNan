<template>
  <section class="classification-editor">
    <div class="editor-header">
      <div>
        <p class="eyebrow">分类成果 · 矢量审校</p>
        <!-- 标题与副标题并排（2026-12-01）：给下方画布多留一行高度 -->
        <div class="editor-title">
          <h1>地物分类矢量编辑</h1>
          <p class="subtitle">
            <template v-if="result">
              矿山 FID {{ result.mine_fid }} · {{ result.year }} 年 · 当前版本 V{{ result.current_revision_no ?? '-' }}
            </template>
            <template v-else>仅编辑当前项目内、已生成的分类矢量成果</template>
          </p>
        </div>
      </div>
      <div class="header-actions">
        <el-button v-if="result && result.vector_status !== 'vector_failed'" plain @click="showRevisions = !showRevisions; panelsHidden.revision = false">{{ showRevisions ? '图斑属性' : '版本记录' }}</el-button>
        <el-button :disabled="saving" plain @click="goBack">{{ minerReturnUrl ? '返回来源列表' : '返回分类结果' }}</el-button>
        <el-button :loading="loading" :disabled="saving" plain @click="reloadResult">重新加载</el-button>
      </div>
    </div>

    <el-alert
      v-if="loadError"
      class="editor-alert"
      type="error"
      :closable="false"
      :title="loadError"
      show-icon
    />

    <el-skeleton v-else-if="loading" :rows="8" animated />

    <template v-else-if="result">
      <!-- 底图覆盖提示独立于 vector_failed 的 v-if/v-else 链：必须放在其前，
           否则工具栏的 v-else 会改绑到本告警，有提示时隐藏整个编辑工具栏 -->
      <el-alert
        v-if="coverageNotice"
        class="editor-alert"
        :type="coverageNotice.level"
        :closable="false"
        :title="coverageNotice.message"
        show-icon
      />

      <!-- 近距离底图（2026-11-28）：当年原始影像叠在项目底图之上；独立 v-if，不参与下方 v-else 链。
           data-coverage：partial 表示影像只盖住矿区一部分（其余只有项目底图），2026-12-01 -->
      <div
        v-if="sourceImageryText"
        class="source-imagery-bar"
        :data-available="sourceImagery?.available ? 'true' : 'false'"
        :data-coverage="sourceImageryCoverage"
      >
        <el-checkbox
          v-if="sourceImagery?.available"
          v-model="sourceImageryVisible"
          size="small"
          @change="applySourceImageryVisibility"
        >显示高清影像</el-checkbox>
        <span class="source-imagery-text">{{ sourceImageryText }}</span>
      </div>

      <!-- 被取代提示（2026-11-24）：概览、台账、变化矩阵、溯源只认"同矿山同年 id 最大的
           那条"成果。生产 3036 条可编辑成果里 2387 条已被更新的推理成果取代，此前编辑它们
           没有任何提示，保存成功却哪里都不体现。与上面的覆盖提示一样独立成链 -->
      <el-alert
        v-if="result.effective === false"
        class="editor-alert"
        type="warning"
        :closable="false"
        title="该成果已被同矿山同年更新的成果取代"
        description="这里保存的修订只保留在本成果自己的版本记录里，不会体现在概览、台账、变化矩阵与溯源中。要修正统计口径，请编辑同一矿山同年里没有“已被取代”标记的那一条成果。"
        show-icon
      />

      <el-alert
        v-if="result.vector_status === 'vector_failed'"
        class="editor-alert"
        type="warning"
        :closable="false"
        :title="`该成果未生成可编辑矢量：${result.vector_error || '自动矢量化失败'}`"
        description="原始分类图仍可在结果列表中查看；当前版本不允许新建或保存矢量。"
        show-icon
      />

      <div v-else class="editor-toolbar">
        <div class="toolbar-state">
          <span class="state-dot" :class="{ dirty: isDirty }" />
          <span>{{ isDirty ? '存在未保存编辑' : '当前版本已保存' }}</span>
          <span>正式 V{{ result.current_revision_no ?? '-' }}</span>
          <span v-if="isDirty">{{ localDraftSaved ? '本机草稿已保存' : '本机草稿待保存' }}</span>
          <span v-if="topologyLoading">正在检查几何</span>
          <span v-if="saving">正在保存</span>
          <span v-if="selectedDrawIds.length" class="selection-count">已选择 {{ selectedDrawIds.length }} 个面</span>
          <!-- 编辑期校验的状态（2026-11-25）：校验中 / 未通过 / 未确认。什么都不显示表示没有需要用户知道的状态 -->
          <span
            v-if="validationNotice.text"
            class="validation-state"
            :class="`is-${validationNotice.tone}`"
            :title="validationNotice.hint"
            data-testid="validation-state"
          >{{ validationNotice.text }}</span>
        </div>
        <div class="toolbar-actions">
          <el-button :type="drawMode === 'simple_select' ? 'primary' : ''" :disabled="saving || sketching" plain @click="activateSelect">选择</el-button>
          <el-button v-if="!splitSession" size="small" :disabled="saving || sketching || merging || simplifying || selectedDrawIds.length !== 1" plain @click="showRevisions = false; panelsHidden.revision = false; startSplit()">拆分选中图斑</el-button>
          <el-button v-if="!splitSession" size="small" :disabled="saving || sketching || merging || simplifying || selectedDrawIds.length !== 1" plain @click="showRevisions = false; panelsHidden.revision = false; startRedraw()">重画选中图斑</el-button>
          <el-button :disabled="saving || sketching || !selectedDrawIds.length" plain @click="deleteSelectedFeatures">删除选中</el-button>
          <el-button :disabled="sketching || !featureRows.length" plain @click="locateDrawFeatures(false)">定位全部图斑</el-button>
          <el-button :disabled="sketching || !selectedDrawIds.length" plain @click="locateDrawFeatures(true)">定位选中图斑</el-button>
          <el-button :disabled="(!canUndo && !sketching) || saving" plain title="Ctrl+Z" @click="undoLastEdit">撤销</el-button>
          <el-button :disabled="!canRedo || saving || sketching" plain title="Ctrl+Y" @click="redoLastEdit">重做</el-button>
          <!-- 绘制进行中仍可放弃：连画到一半的草稿一起丢弃，resetDrawing 负责先结束绘制模式。
               拆分 / 重画进行中才禁用——那时 discardAllEdits 本来就直接返回，会话用自己的「取消」退出 -->
          <el-button :disabled="!isDirty || saving || !!splitSession" plain @click="discardAllEdits">放弃全部修改</el-button>
          <el-button
            :loading="merging"
            :disabled="selectedDrawIds.length < 2 || mixedClassSelection || saving || merging || sketching"
            :title="mixedClassSelection ? '仅支持合并同地类的面' : '合并同地类的相邻选中面'"
            plain
            @click="mergeSelectedFeatures"
          >
            合并选中
          </el-button>
          <el-button
            :loading="simplifying"
            :disabled="!selectedDrawIds.length || saving || simplifying || sketching"
            plain
            title="按影像分辨率与图斑大小轻度简化选中面边缘（偏离不超过 1 个像元，面积变化不超过 3%）"
            @click="simplifySelectedFeatures"
          >
            消除锯齿
          </el-button>
          <el-button
            :loading="exporting"
            :title="isDirty ? '导出当前画布（含未保存修改）的 GeoJSON 草稿' : '导出已保存版本的 GeoJSON'"
            plain
            @click="downloadCurrent"
          >
            {{ isDirty ? '导出草稿 GeoJSON' : '导出已保存 GeoJSON' }}
          </el-button>
          <el-button type="primary" :disabled="!isDirty" :loading="saving" @click="saveDrawing">保存新版本</el-button>
        </div>
      </div>

      <div
        v-if="result.vector_status !== 'vector_failed'"
        class="editor-workspace"
        :class="{ 'class-hidden': panelsHidden.class, 'revision-hidden': panelsHidden.revision }"
      >
        <!-- 两侧面板可收起（2026-12-01）：小屏幕上它们要占掉近一半宽度，顶点编辑需要大画布 -->
        <button
          v-if="panelsHidden.class"
          class="panel-strip"
          type="button"
          title="展开图斑面板"
          @click="togglePanel('class')"
        >图斑</button>
        <aside v-else class="editor-panel class-panel">
          <div class="panel-heading">
            <span>图斑与复核</span>
            <button class="panel-toggle" type="button" title="收起，给地图腾出宽度" @click="togglePanel('class')">收起</button>
          </div>
          <nav class="work-tabs" aria-label="作业队列">
            <button type="button" :class="{ active: leftTab === 'features' }" @click="leftTab = 'features'">图斑</button>
            <button type="button" :class="{ active: leftTab === 'review' }" @click="leftTab = 'review'">智能复核</button>
            <button type="button" :class="{ active: leftTab === 'topology' }" @click="leftTab = 'topology'">几何检查</button>
          </nav>
          <el-button size="small" :loading="topologyLoading" :disabled="saving || sketching" plain @click="leftTab = 'topology'; inspectTopology()">检查几何</el-button>
          <p v-if="leftTab === 'review' && !reviewLoading && !reviewActive" class="panel-note">请从成果列表的智能复核入口打开复核线索。</p>
          <p v-if="leftTab === 'topology' && !topologyLoading && !topologyReport" class="panel-note">点击“检查几何”查看当前画布的检查结果。</p>
          <div v-if="(reviewLoading || reviewActive) && leftTab === 'review'" class="review-strip" data-test="review-strip">
            <strong>复核线索</strong>
            <span>{{ reviewLoading ? '读取中…' : reviewPositionLabel }}</span>
            <div class="feature-navigation">
              <button type="button" :disabled="reviewLoading || sketching || !pendingReviewSuspects.length" @click="stepReview(-1)">上一处</button>
              <button type="button" :disabled="reviewLoading || sketching || !pendingReviewSuspects.length" @click="stepReview(1)">下一处</button>
            </div>
            <small v-if="!reviewLoading">面积小于 {{ reviewThreshold }} m² 的图斑，从小到大逐个查看；删除或放大后自动跳过，保存后重新筛查。</small>
          </div>
          <details v-if="topologyReport && leftTab === 'topology'" class="feature-list topology-report" open data-test="topology-report">
            <summary>几何检查：{{ topologyReport.overlaps.length }} 对重叠</summary>
            <p>{{ topologySummary(topologyReport.overlaps) }}</p>
            <p>覆盖减少 {{ formatTopologyArea(topologyReport.coverage.lost_area_m2) }} m²；增加 {{ formatTopologyArea(topologyReport.coverage.gained_area_m2) }} m²。原有空白不会自动填充。</p>
            <div class="feature-navigation">
              <button v-if="topologyReport.coverage.lost_bounds" type="button" :disabled="sketching" @click="locateCoverage('lost')">定位覆盖减少</button>
              <button v-if="topologyReport.coverage.gained_bounds" type="button" :disabled="sketching" @click="locateCoverage('gained')">定位覆盖增加</button>
            </div>
            <div v-for="(item, i) in topologyReport.overlaps.slice(topologyPage * 50, (topologyPage + 1) * 50)" :key="i">
              <button type="button" class="feature-row" :disabled="sketching" @click="locateTopology(item)">
                <span>{{ topologyRowLabel(item) }} · {{ item.relation === 'same_class' ? '同地类' : '不同地类' }}</span>
                <small>{{ item.feature_ids.join(' / ') }} · {{ item.class_codes.map(className).join(' / ') }} · 当前 {{ formatTopologyArea(item.area_m2) }} m²</small>
                <small>新增 {{ formatTopologyArea(item.added_area_m2) }} m² · 减少 {{ formatTopologyArea(item.removed_area_m2) }} m²</small>
              </button>
              <div v-if="item.added_bounds || item.removed_bounds" class="feature-navigation">
                <button v-if="item.added_bounds" type="button" :disabled="sketching" @click="locateTopologyPart(item, 'added')">定位新增处</button>
                <button v-if="item.removed_bounds" type="button" :disabled="sketching" @click="locateTopologyPart(item, 'removed')">定位减少处</button>
              </div>
            </div>
            <div v-if="topologyReport.overlaps.length > 50" class="feature-navigation">
              <button type="button" :disabled="topologyPage === 0" @click="topologyPage--">上一页</button>
              <span>{{ topologyPage + 1 }} / {{ Math.ceil(topologyReport.overlaps.length / 50) }}</span>
              <button type="button" :disabled="(topologyPage + 1) * 50 >= topologyReport.overlaps.length" @click="topologyPage++">下一页</button>
            </div>
          </details>
          <details v-show="leftTab === 'features'" class="feature-list" open>
            <summary>图斑列表（{{ featureRows.length }}）</summary>
            <input v-model="featureSearch" aria-label="搜索图斑编号" placeholder="搜索图斑编号">
            <select v-model="featureClassFilter" aria-label="筛选图斑地类">
              <option value="">全部地类</option>
              <option v-for="definition in result.classes || []" :key="definition.class_code" :value="String(definition.class_code)">{{ definition.class_name_zh || definition.class_name }}</option>
            </select>
            <div class="feature-navigation">
              <button type="button" :disabled="!filteredFeatureRows.length || sketching" @click="navigateFeature(-1)">上一个图斑</button>
              <button type="button" :disabled="!filteredFeatureRows.length || sketching" @click="navigateFeature(1)">下一个图斑</button>
            </div>
            <p v-if="!filteredFeatureRows.length">没有匹配图斑</p>
            <button v-for="row in filteredFeatureRows" :key="row.id" type="button" class="feature-row parcel-row" :class="{ active: selectedDrawIds.includes(row.id) }" :disabled="sketching" :title="row.label" @click="locateFeature(row.id)">
              <span class="parcel-main"><i class="class-swatch" :style="{ backgroundColor: classColor((result.classes || []).find(item => item.class_code === row.classCode) || { class_code: row.classCode }) }" />{{ className(row.classCode) }} · {{ formatArea(row.area) }} m²</span><small class="parcel-id">{{ row.label }}</small>
            </button>
          </details>
        </aside>

        <div class="map-card" :class="{ 'rollback-pending': rollbackPending }">
          <div ref="mapContainer" class="classification-map" />
          <div v-if="splitSession" class="split-drawing-overlay" :class="{ preview: splitSession.parts }" @click.stop.prevent="addSplitPoint" />
          <div v-if="rollbackPending" class="map-freeze-note" data-test="rollback-pending">正在用历史版本创建新版本，地图暂不可操作…</div>
          <div v-if="!hasBasemap" class="map-notice">
            当前项目没有可用底图，仍可编辑已有矢量；建议在 Miner 项目工作台先完成离线底图切片并启用。
          </div>
        </div>

        <button
          v-if="panelsHidden.revision"
          class="panel-strip revision-strip"
          type="button"
          title="展开属性面板"
          @click="togglePanel('revision')"
        >属性</button>
        <aside v-else class="editor-panel revision-panel">
          <div v-show="!showRevisions">
            <div class="panel-heading"><span>图斑属性与地类</span><small>选中图斑后可修改地类；未选中时设置新建默认地类。</small><button class="panel-toggle" type="button" @click="togglePanel('revision')">收起</button></div>
          <div v-if="splitSession" class="feature-selection" data-test="split-session">
            <strong>{{ splitSession.parts ? (splitSession.kind === 'redraw' ? '重画预览' : '拆分预览') : (splitSession.kind === 'redraw' ? '绘制新边界' : '绘制切割线') }}</strong>
            <p v-if="!splitSession.parts">{{ splitSession.kind === 'redraw' ? '请绘制新的图斑边界。' : '请绘制穿过选中图斑的切割线。' }}请在地图上依次点击各点；绘制时地图暂不可平移，完成后可预览或取消。{{ splitSession.kind === 'redraw' ? '原有内环会保留，必须位于新边界内。' : '' }}</p>
            <p v-else>{{ splitSession.kind === 'redraw' ? '保留原图斑编号、地类及内环。' : `将生成 ${splitSession.parts.length} 个继承原地类的新图斑。` }}原面积约 {{ formatTopologyArea(splitSession.originalArea) }} m²，新面积约 {{ formatTopologyArea(splitSession.partsArea) }} m²；相对基准覆盖减少 {{ formatTopologyArea(splitSession.lostArea) }} m²、增加 {{ formatTopologyArea(splitSession.gainedArea) }} m²。{{ splitSession.overlapText }}。</p>
            <div class="feature-navigation">
              <button v-if="!splitSession.parts" type="button" :disabled="splitSession.busy || splitSession.points.length < (splitSession.kind === 'redraw' ? 3 : 2)" @click="finishSplitLine">{{ splitSession.kind === 'redraw' ? '预览重画' : '预览拆分' }}</button>
              <button v-else type="button" :disabled="splitSession.busy" @click="applySplitPreview">{{ splitSession.kind === 'redraw' ? '确认重画' : '确认拆分' }}</button>
              <button type="button" @click="cancelSplit">{{ splitSession.kind === 'redraw' ? '取消重画' : '取消拆分' }}</button>
            </div>
          </div>
          <div v-if="selectedRows.length" class="feature-selection">
            <template v-if="selectedRows.length === 1">
              <strong>图斑 {{ selectedRows[0].label }}</strong>
              <div>地类：{{ className(selectedRows[0].classCode) }}</div>
              <div>面积约 {{ formatArea(selectedRows[0].area) }} m² · {{ selectedRows[0].vertices }} 个顶点</div>
            </template>
            <template v-else>
              <strong>已选 {{ selectedRows.length }} 个图斑</strong>
              <div>地类：{{ mixedClassSelection ? '混合' : className(selectedRows[0].classCode) }}</div>
              <div>面积合计约 {{ formatArea(selectedArea) }} m²</div>
              <small>各图斑面积相加，重叠部分会重复计算；正式统计以后端为准。</small>
            </template>
          </div>
          <div v-else class="feature-selection">尚未选中图斑</div>
          <strong class="class-label">{{ selectedRows.length ? '修改选中图斑地类' : '新建图斑默认地类' }}</strong>
          <button
            v-for="definition in result.classes || []"
            :key="definition.class_code"
            class="class-option"
            :class="{ active: displayedClassCode === definition.class_code }"
            type="button"
            :disabled="saving || sketching"
            @click="selectClass(definition.class_code)"
          >
            <span class="class-swatch" :style="{ backgroundColor: classColor(definition) }" />
            <span>{{ definition.class_name_zh || definition.class_name }}</span>
            <small>{{ definition.class_name }}</small>
          </button>
          <label class="fill-control">填充透明度 <input v-model.number="fillOpacity" type="range" min="0" max="0.8" step="0.01" @input="applyFillOpacity"> {{ Math.round(fillOpacity * 100) }}%</label>
          <label class="fill-control"><input v-model="outlineOnly" type="checkbox" @change="applyFillOpacity"> 仅显示边界</label>
          </div>
          <div v-show="showRevisions">
          <div class="panel-heading">
            <span>版本记录</span>
            <small>对比历史版本，回滚会创建新版本</small>
            <button class="panel-toggle" type="button" title="收起，给地图腾出宽度" @click="togglePanel('revision')">收起</button>
          </div>
          <!-- 版本列表不阻塞首屏（2026-11-23 P1）：加载中不得显示"暂无版本记录"误导用户 -->
          <div v-if="revisionsLoading" class="revision-loading">版本记录加载中…</div>
          <el-empty v-else-if="!revisions.length" description="暂无版本记录" :image-size="72" />
          <div v-else>
            <div class="feature-selection revision-compare" data-test="revision-comparison">
              <strong>版本对比</strong>
              <label>原版本 <select v-model.number="compareFrom" aria-label="原版本" @change="comparison = null"><option v-for="item in revisions" :key="item.revision_no" :value="item.revision_no">V{{ item.revision_no }}</option></select></label>
              <label>目标版本 <select v-model.number="compareTo" aria-label="目标版本" @change="comparison = null"><option v-for="item in revisions" :key="item.revision_no" :value="item.revision_no">V{{ item.revision_no }}</option></select></label>
              <button type="button" :disabled="comparing || sketching" @click="compareRevisions">{{ comparing ? '对比中…' : '查看差异' }}</button>
              <button type="button" :disabled="saving || sketching || isDirty || compareTo == null || compareTo === result.current_revision_no" data-test="rollback-preview" @click="rollbackToSelected">预览回滚到目标版本</button>
              <small v-if="isDirty" class="rollback-hint">画布有未保存的修改：请先保存或放弃，再预览回滚。</small>
              <small v-else-if="compareTo === result.current_revision_no" class="rollback-hint">目标版本就是当前版本，没有需要恢复的内容。</small>
              <template v-if="comparison">
                <p>V{{ comparison.from_revision.revision_no }} → V{{ comparison.to_revision.revision_no }}：新增 {{ comparison.counts.added }}，删除 {{ comparison.counts.removed }}，改类 {{ comparison.counts.class_changed }}，几何变化 {{ comparison.counts.geometry_changed }}。</p>
                <small>原版本：{{ comparison.from_revision.author }} · {{ formatTime(comparison.from_revision.created_at) }}<br>目标版本：{{ comparison.to_revision.author }} · {{ formatTime(comparison.to_revision.created_at) }}</small>
                <small>历史版本只读；地图定位不会替换当前画布。{{ isDirty ? '画布含未保存修改，不能作为版本快照。' : '' }}</small>
                <p v-if="!comparison.changes.length">两版本没有图斑差异。</p>
                <button v-for="row in comparison.changes.slice(comparisonPage*50,(comparisonPage+1)*50)" :key="row.feature_id" type="button" class="feature-row" :disabled="sketching" @click="locateRevisionDifference(row)">
                  <span>{{ row.feature_id }} · {{ revisionChangeLabel(row) }}</span>
                  <small>{{ row.before_class_code === null ? '无' : className(row.before_class_code) }} → {{ row.after_class_code === null ? '无' : className(row.after_class_code) }} · 面积 {{ formatTopologyArea(row.before_area_m2) }} → {{ formatTopologyArea(row.after_area_m2) }} m²</small>
                </button>
                <div v-if="comparison.changes.length > 50" class="feature-navigation"><button type="button" :disabled="comparisonPage === 0" @click="comparisonPage--">上一页</button><span>{{ comparisonPage+1 }}</span><button type="button" :disabled="(comparisonPage+1)*50 >= comparison.changes.length" @click="comparisonPage++">下一页</button></div>
              </template>
            </div>
            <ol class="revision-list">
            <li v-for="revision in revisionsNewestFirst" :key="revision.revision_no">
              <div>
                <strong>V{{ revision.revision_no }}</strong>
                <span>{{ revision.source === 'auto' ? '自动基线' : revision.source === 'rollback' ? '回滚' : '人工编辑' }}</span>
              </div>
              <small>{{ revision.feature_count }} 个面 · {{ revision.author || (revision.source === 'auto' ? '自动成果' : '作者未知') }} · {{ formatTime(revision.created_at) }}</small>
            </li>
            </ol>
          </div>
          </div>
          <!-- 键盘操作说明（2026-11-24）：此前的说明一个键都没提。放在版本记录下方——
               那里有整块空白；放进左侧地类面板会被面板高度裁掉、要在面板里滚动才看得到 -->
          <details class="key-hints">
            <summary>操作帮助与快捷键</summary>
            <p>使用绘制工具新建面；单击选中后可改类或编辑顶点，Shift+点击可多选。应用编辑仅修改画布，保存后生成正式版本。</p>
            <ul>
              <li><kbd>回车</kbd> / <kbd>双击</kbd> / 单击起点：完成绘制；<kbd>Esc</kbd>：取消绘制、退出顶点编辑或取消选中</li>
              <li>绘制中 <kbd>Backspace</kbd> / <kbd>Delete</kbd> / <kbd>Ctrl</kbd>+<kbd>Z</kbd>：退回上一个点</li>
              <li>顶点模式下：单击顶点后拖动，<kbd>Delete</kbd> 删除该顶点；点边上的小圆点可加顶点</li>
              <li><kbd>Ctrl</kbd>+<kbd>Z</kbd> / <kbd>Ctrl</kbd>+<kbd>Y</kbd>：撤销 / 重做</li>
            </ul>
          </details>
        </aside>
      </div>
    </template>
  </section>
</template>

<script>
import { Map, NavigationControl } from 'maplibre-gl';
import MapboxDraw from '@mapbox/mapbox-gl-draw';
import 'maplibre-gl/dist/maplibre-gl.css';
import '@mapbox/mapbox-gl-draw/dist/mapbox-gl-draw.css';

import {
  exportClassificationResult,
  getClassificationQualityReview,
  getClassificationResult,
  getClassificationRevisions,
  getClassificationSourceImagery,
  checkClassificationTopology,
  compareClassificationRevisions,
  previewClassificationRollback,
  rollbackClassificationRevision,
  splitClassificationGeometry,
  saveCheckedClassificationRevision,
  simplifyClassificationGeometries,
  unionClassificationGeometries,
  validateClassificationGeometries,
} from '@/api/classificationResults';
import global from '@/global';
// 登录过期时不离开页面（见 utils/authRedirect.js）：本组件登记“是否有未保存的编辑”
import { setUnsavedEditsProvider } from '@/utils/unsavedEdits.js';
import {
  clearEditDraft,
  clearEditDraftIfUnchanged,
  decideDraftAction,
  loadResultDrafts,
  saveEditDraft,
  sessionDraftKey,
} from '@/utils/editDraftStore.js';
import {
  DRAW_POINT_STYLES,
  SKETCH_MODE,
  basemapCoverageNotice,
  buildAssignedFeatureIdMap,
  buildEditableFeatureCollection,
  createGuardedDirectSelect,
  createGuardedSimpleSelect,
  createStepBackDrawPolygon,
  describeVertexDeletionBlockers,
  draftExportFilename,
  isEditableVectorStatus,
  resolveFocusBounds,
  resolveSecureTileTemplate,
  resolveTileZoomRange,
  rewriteFeatureCollectionJson,
} from '@/utils/classificationEditor.mjs';
import { createEditorHistory } from '@/utils/classificationEditorHistory.mjs';
import { prepareSplitCandidate, prepareRedrawCandidate, redrawGeometry } from '@/utils/editorSplit.mjs';
import { describeOverlapAttention, overlapRowLabel, rollbackConfirmMessage, rollbackFailureMessage } from '@/utils/editorTopology.mjs';
import { bindReviewSuspects, neighboringReviewSuspect, pendingReviewSuspects, readReviewContext } from '@/utils/editorReview.mjs';
import { featureSummary, selectionClass, filterFeatureRows, shortcutAction, survivingSelection, setEditorMode, canApplyMerge, locateCollection, unsavedWork, completedDraftJson, hoveredFeatureId, geometryStamp } from '@/utils/editorFeatureList.mjs';
import {
  SOURCE_IMAGERY_LAYER_ID,
  SOURCE_IMAGERY_SOURCE_ID,
  describeSourceImagery,
  sourceImageryBeforeId,
  sourceImageryCoverageState,
  sourceImagerySpec,
} from '@/utils/editorSourceImagery.mjs';
import { beyondNativeHint, defaultLocateZoom, effectiveMetersPerPixel, effectiveResolution, formatMeters, isBeyondNative } from '@/utils/editorZoom.mjs';
import {
  createSimplifiedRegistry,
  createValidationCoordinator,
  createValidationScheduler,
  describeValidationSummary,
  geometryKey,
  geometryKeysOf,
  matchVerdicts,
  parseSimplifyResponse,
  parseUnionResponse,
  simplifyMessages,
  summarizeSimplify,
} from '@/utils/classificationEditorValidation.mjs';
import { saveBlobAsFile } from '@/utils/blobDownload.mjs';
import {
  classColor as resolveClassColor,
  classColorExpression,
} from '@/utils/classificationColors.mjs';
import { buildMinerReturnUrl, readClassificationResultContext } from '@/utils/classificationResultContext.mjs';


const FALLBACK_CENTER = [104.2, 25.1];
const FALLBACK_ZOOM = 5;
// 编辑完成后多久，把这段时间内新建或改动过的面一次性送去后端校验。mapbox-gl-draw 的
// draw.update 只在鼠标释放、增删顶点时各发一次，拖动过程中没有事件，不需要再按鼠标事件节流
const VALIDATION_DEBOUNCE_MS = 200;
// 待校验的面是刚画出来的，还是改过顶点 / 拖动过的——决定越界提示里的下一步
const VALIDATION_ACTION_CREATE = 'create';
const VALIDATION_ACTION_UPDATE = 'update';
const POLYGON_GEOMETRY_TYPES = new Set(['Polygon', 'MultiPolygon']);
// 合并请求失败、且后端没有给出具体原因时的兜底文案
const MERGE_FAILURE_FALLBACK = '几何无效或边界过于复杂，可手动调整后重试';

function emptyFeatureCollection() {
  return { type: 'FeatureCollection', features: [] };
}

function drawStyles() {
  return [
    {
      id: 'gl-draw-polygon-fill',
      type: 'fill',
      filter: ['all', ['==', '$type', 'Polygon']],
      paint: {
        'fill-color': ['case', ['==', ['get', 'active'], 'true'], '#f59e0b', classColorExpression()],
        'fill-opacity': 0.18,
      },
    },
    {
      id: 'gl-draw-lines',
      type: 'line',
      filter: ['any', ['==', '$type', 'LineString'], ['==', '$type', 'Polygon']],
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: {
        'line-color': ['case', ['==', ['get', 'active'], 'true'], '#f59e0b', classColorExpression()],
        // mapbox-gl-draw 的 active 是字符串 'true'/'false'（constants.activeStates），
        // 官方 theme 即 ['==',['get','active'],'true']；dasharray 数组字面量必须
        // literal 包裹（裸数组被 style-spec 当表达式解析，加层抛错中断渲染）
        'line-dasharray': ['case', ['==', ['get', 'active'], 'true'], ['literal', [0.2, 2]], ['literal', [2, 0]]],
        'line-width': ['case', ['==', ['get', 'active'], 'true'], 3.5, 2],
      },
    },
    {
      id: 'gl-draw-point-outer',
      type: 'circle',
      filter: ['all', ['==', '$type', 'Point'], ['==', 'meta', 'feature']],
      paint: { 'circle-radius': 6, 'circle-color': '#ffffff' },
    },
    {
      id: 'gl-draw-point-inner',
      type: 'circle',
      filter: ['all', ['==', '$type', 'Point'], ['==', 'meta', 'feature']],
      paint: { 'circle-radius': 4, 'circle-color': classColorExpression() },
    },
    {
      id: DRAW_POINT_STYLES.vertex.id,
      type: 'circle',
      filter: ['all', ['==', '$type', 'Point'], ['==', 'meta', 'vertex'], ['!=', 'mode', 'simple_select']],
      paint: { 'circle-radius': DRAW_POINT_STYLES.vertex.radius, 'circle-color': '#ffffff' },
    },
    {
      id: 'gl-draw-vertex-inner',
      type: 'circle',
      filter: ['all', ['==', '$type', 'Point'], ['==', 'meta', 'vertex'], ['!=', 'mode', 'simple_select']],
      paint: { 'circle-radius': 5, 'circle-color': '#f59e0b' },
    },
    {
      id: DRAW_POINT_STYLES.midpoint.id,
      type: 'circle',
      filter: ['all', ['==', 'meta', 'midpoint']],
      paint: { 'circle-radius': DRAW_POINT_STYLES.midpoint.radius, 'circle-color': '#f59e0b' },
    },
  ];
}

function validBounds(value) {
  if (!Array.isArray(value) || value.length !== 4 || !value.every(Number.isFinite)) return null;
  const [west, south, east, north] = value;
  if (west < -180 || east > 180 || south < -90 || north > 90 || west >= east || south >= north) return null;
  return value;
}

function createClientFeatureId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `client-${crypto.randomUUID()}`;
  }
  return `client-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

// 两个几何的坐标是否逐一相同。合并 / 简化从同步计算变成网络请求后（2026-11-24），
// 画布在请求期间仍可编辑：某个面被拖动、删除或被撤销 / 重做换掉时，响应对应的是旧几何，
// 不能套用到新画布上（否则刚做的修改被悄悄覆盖）。这里只做逐值相等比较，不做几何判定
function sameGeometry(left, right) {
  const key = geometryKey(left);
  return key !== null && key === geometryKey(right);
}

function protocolError(message) {
  return Object.assign(new Error(message), { kind: 'protocol' });
}

// 请求失败时给用户看的原因：优先后端 details.reason（422 时说明是哪个面、为什么），
// 其次是响应拦截器给出的 message
function requestFailureReason(error, fallback) {
  return error?.details?.reason || error?.message || fallback;
}

function filenameFromContentDisposition(value) {
  const match = /filename="?([^";]+)"?/i.exec(String(value || ''));
  return match ? match[1] : 'classification-result.geojson';
}

export default {
  name: 'ClassificationResultEditor',
  data() {
    return {
      context: null,
      result: null,
      revisions: [],
      compareFrom: null,
      compareTo: null,
      comparison: null,
      comparisonPage: 0,
      comparing: false,
      // 版本列表加载中（不阻塞首屏，A2）：为真时版本面板显示"版本记录加载中…"
      revisionsLoading: false,
      loading: true,
      loadError: '',
      // 底图覆盖提示（2026-11-23 处置 B）：null=不提示
      coverageNotice: null,
      saving: false,
      // 回滚提交在途（2026-12-05）：地图冻结，不能在这个时候再改画布
      rollbackPending: false,
      topologyLoading: false,
      topologyReport: null,
      topologySnapshot: null,
      topologyPage: 0,
      splitSession: null,
      exporting: false,
      // 合并 / 简化是网络请求（2026-11-24）：在途期间按钮禁用并阻止重入
      merging: false,
      simplifying: false,
      isDirty: false,
      localDraftSaved: false,
      activeClassCode: 0,
      selectedDrawIds: [],
      featureRows: [],
      featureSearch: '',
      featureClassFilter: '',
      fillOpacity: 0.18,
      showRevisions: false,
      leftTab: 'features',
      outlineOnly: false,
      // 复核线索导航（Miner「智能复核」跳转带来，契约 §6.3）：线索按 feature_id 记录，只存在内存里；
      // 是否仍需处理按画布现状即时判断，不落库、不写浏览器存储
      reviewActive: false,
      reviewLoading: false,
      reviewSuspects: [],
      reviewThreshold: null,
      // 选中面的地类集合（合并按钮置灰依据，E2-b）：与 selectedDrawIds 同步维护，
      // 只经 setSelectedDrawIds 写入
      selectedClassCodes: [],
      // 绘制库当前模式（draw.modechange 同步）：为 draw_polygon 时表示"有画到一半的草稿"。
      // 撤销按钮据此保持可用（绘制中撤销=退回上一个顶点），保存/导出据此拦截
      drawMode: 'simple_select',
      // 撤销/重做历史（纯逻辑在 utils/classificationEditorHistory.mjs），
      // canUndo/canRedo 以 data 字段同步供模板响应
      history: null,
      canUndo: false,
      canRedo: false,
      suppressDrawEvents: false,
      // 编辑期校验的状态汇总（校验中 / 未通过 / 未确认的面各有多少），只经协调器的 onChange 写入
      validationSummary: { pending: 0, invalid: 0, unknown: 0 },
      // 编辑代次：所有经 recordMutation 的修改递增。保存响应据此识别"保存
      // 期间又发生的新编辑"（配合提交快照比对兜底未结束手势，见 saveDrawing）
      editGeneration: 0,
      map: null,
      draw: null,
      tileTemplate: null,
      // 近距离编辑用的当年原始影像（叠在项目底图之上）；null 表示尚未取到
      sourceImagery: null,
      sourceImageryVisible: true,
      // 画面是否已放大超过影像原生分辨率（2026-12-03）：为真时影像说明栏末尾加一句提示
      beyondNative: false,
      nativeMetersText: '',
      // 两侧面板（地类 / 版本记录）是否收起，收起后宽度让给地图
      panelsHidden: { class: false, revision: false },
      mapResizeObserver: null,
      hostResizeObserver: null,
    };
  },
  computed: {
    minerReturnUrl() {
      return buildMinerReturnUrl(window.location.search, process.env.VUE_APP_MINER_URL || 'http://localhost:4000', window.location.hostname);
    },
    hasBasemap() {
      return Boolean(this.tileTemplate) || Boolean(this.sourceImagery?.available);
    },
    sourceImageryText() {
      const base = describeSourceImagery(this.sourceImagery);
      if (!this.beyondNative) return base;
      // 超过原生分辨率的提示写在这条说明里：一句、常驻、随缩放出现或消失，不弹窗、不重复
      const hint = beyondNativeHint(this.effectiveNativeMeters(), this.effectiveNativeLayer());
      return base ? `${base} · ${hint}` : hint;
    },
    sourceImageryCoverage() {
      return sourceImageryCoverageState(this.sourceImagery);
    },
    // 选中面地类不一致（E2-b）：合并按钮置灰并用 title 说明，
    // 不再等用户点了才报"仅支持合并同地类的面"
    mixedClassSelection() {
      return this.selectedClassCodes.length > 1;
    },
    displayedClassCode() { return selectionClass(this.selectedClassCodes, this.activeClassCode); },
    filteredFeatureRows() { return filterFeatureRows(this.featureRows, this.featureSearch, this.featureClassFilter); },
    // 版本列表新的在前（2026-12-05 界面验收）：原来从 V0 往后排，版本一多（1366 宽下六七版）刚保存或
    // 回滚出来的那一版落在面板可视区之外，要滚动才看得到。只影响列表的显示顺序，下拉选项不变
    revisionsNewestFirst() { return [...(this.revisions || [])].reverse(); },
    selectedRows() {
      const ids = new Set(this.selectedDrawIds);
      return this.featureRows.filter((row) => ids.has(row.id));
    },
    selectedArea() { return this.selectedRows.reduce((sum, row) => sum + row.area, 0); },
    // 图斑编号（properties.feature_id）→ 图斑行。复核线索只认编号，画布内部的 draw id 不对外
    featureByLabel() {
      const byLabel = new globalThis.Map();
      for (const row of this.featureRows) {
        if (row.label && !byLabel.has(row.label)) byLabel.set(row.label, row);
      }
      return byLabel;
    },
    selectedReviewFeatureId() { return this.selectedRows.length === 1 ? this.selectedRows[0].label : null; },
    pendingReviewSuspects() {
      if (!this.reviewActive) return [];
      return pendingReviewSuspects(this.reviewSuspects, this.reviewThreshold, (featureId) => this.featureByLabel.get(featureId)?.area ?? null);
    },
    reviewPositionLabel() {
      const pending = this.pendingReviewSuspects;
      if (!pending.length) return this.reviewSuspects.length ? '线索都已处理，保存后重新筛查' : '当前阈值下没有细碎图斑';
      const index = pending.findIndex((item) => item.featureId === this.selectedReviewFeatureId);
      const row = index < 0 ? null : this.featureByLabel.get(pending[index].featureId);
      return index < 0 ? `共 ${pending.length} 处待处理` : `第 ${index + 1} / ${pending.length} 处 · 约 ${this.formatArea(row?.area)} m²`;
    },
    // 绘制进行中（响应式，供模板用；判定口径同 isSketching）
    sketching() {
      return this.drawMode === SKETCH_MODE || Boolean(this.splitSession);
    },
    // 工具区里那一句校验状态：文案、色调（校验中 / 未通过 / 未确认）与悬停说明
    validationNotice() {
      return describeValidationSummary(this.validationSummary);
    },
  },
  watch: {
    drawMode(mode) { this.applyDrawPointVisibility(mode); },
    '$route.fullPath'() {
      if (this.routeRollbackPath === this.$route.fullPath) {
        this.routeRollbackPath = null;
        return;
      }
      this.reloadResult();
    },
  },
  created() {
    this.draftSessionId = this.newDraftSession();
    this.draftWriteQueue = Promise.resolve(true);
    // 编辑完成后的权威校验（2026-11-24）：面的合法性由后端几何引擎判定，与保存共用同一个
    // 判定函数。此前前端自带三套几何判定（turf booleanWithin、采样式越界检测、手写的有效性
    // 镜像），真实数据上 33% 的图斑被误报越界。
    // 收集 + 防抖、逐面状态（校验中 / 合法 / 不合法 / 未确认）、过期结论的判定、提示文案，
    // 都在 utils/classificationEditorValidation.mjs 里（纯逻辑，有行为测试）；这里只注入取几何、
    // 发请求与弹提示。不放进 data()：它们不需要响应式，放进去反而会让 Vue 把内部的集合包成响应式代理
    this.validationScheduler = createValidationScheduler({
      delayMs: VALIDATION_DEBOUNCE_MS,
      validate: (drawIds) => this.validateDrawGeometries(drawIds),
      onVerdicts: (verdicts) => this.validationCoordinator.verdicts(verdicts),
      onFailure: (failure) => this.reportValidationFailure(failure),
    });
    this.validationCoordinator = createValidationCoordinator({
      readGeometryKey: (drawId) => this.liveGeometryKey(drawId),
      requestValidation: (ids, action) => this.validationScheduler.request(ids, action),
      onChange: (summary) => { this.validationSummary = summary; },
      warn: (text) => this.$message.warning(text),
      // 「未确认」会连续出现（断网时每改一笔就一次）：同样内容的提示合并成一条
      warnMerged: (text) => this.$message.warning({ message: text, grouping: true }),
    });
    // 已是消除锯齿结果的面：接口不保证幂等，对没再改过的面不重复简化
    this.simplifiedResults = createSimplifiedRegistry();
    this.featureSummaryCache = new globalThis.Map();
  },
  mounted() {
    document.addEventListener('keydown', this.handleKeydown);
    window.addEventListener('beforeunload', this.handleBeforeUnload);
    this.observeHostResize();
    setUnsavedEditsProvider(() => unsavedWork(this.isDirty, this.isSketching()));
    this.reloadResult();
  },
  beforeUnmount() {
    // 路由守卫之后仍可能有异步认证等待；卸载前捕获此期间完成的最后修改。
    if (this.isDirty && this.draw && this.result) this.writeLocalDraft(this.currentDraftKey());
    document.removeEventListener('keydown', this.handleKeydown);
    window.removeEventListener('beforeunload', this.handleBeforeUnload);
    this.hostResizeObserver?.disconnect();
    this.hostResizeObserver = null;
    setUnsavedEditsProvider(null);
    this.destroyMap();
    // 组件销毁后丢弃在途响应（route query 变化会复用实例并发起第二次 reload）
    this.reloadSeq = -1;
    if (this.draftTimer) {
      clearTimeout(this.draftTimer);
      this.draftTimer = null;
    }
  },
  // 审校几十个图斑的误触保护：isDirty 时离开路由必须显式确认（P1-7，
  // geoview-glass-smoke 在案 knownBug 的反转目标）
  async beforeRouteLeave(to, from, next) {
    if (!(await this.confirmDiscardUnsaved())) {
      next(false);
      return;
    }
    if (!(await this.flushLocalDraft())) {
      next(false);
      return;
    }
    next();
  },
  async beforeRouteUpdate(to, from, next) {
    if (this.routeRollbackPath === to.fullPath) {
      next();
      return;
    }
    if (!(await this.confirmDiscardUnsaved()) || !(await this.flushLocalDraft())) {
      next(false);
      return;
    }
    this.routeReloadConfirmed = { target: to.fullPath, previous: from.fullPath };
    next();
  },
  methods: {
    newDraftSession() {
      const random = new Uint32Array(4);
      window.crypto.getRandomValues(random);
      return Array.from(random, (value) => value.toString(16).padStart(8, '0')).join('');
    },
    // 三处未保存丢弃防线共用（P1-7）：重新加载 / 路由切换 / 浏览器关闭或刷新
    confirmDiscardUnsaved() {
      if (!unsavedWork(this.isDirty, this.isSketching())) return Promise.resolve(true);
      return this.$confirm(
        this.isSketching()
          ? '正在绘制的图斑尚未完成，离开将丢弃它。已完成的未保存编辑会保留为本机草稿，撤销记录将清空。'
          : '当前存在未保存的编辑。继续将保留本机草稿，但会清空当前撤销记录。',
        '未保存提醒',
        { confirmButtonText: '保留草稿并继续', cancelButtonText: '继续编辑', type: 'warning' },
      )
        .then(() => true)
        .catch(() => false);
    },
    handleBeforeUnload(event) {
      if (!unsavedWork(this.isDirty, this.isSketching())) return;
      this.flushLocalDraft();
      // 浏览器约定：preventDefault + returnValue 才会弹原生离开确认
      event.preventDefault();
      event.returnValue = '';
    },
    async reloadResult() {
      const routeTransition = this.routeReloadConfirmed?.target === this.$route.fullPath
        ? this.routeReloadConfirmed : null;
      this.routeReloadConfirmed = null;
      if (!routeTransition) {
        if (!(await this.confirmDiscardUnsaved())) return;
      }
      if (!(await this.flushLocalDraft())) {
        if (routeTransition && this.$route.fullPath === routeTransition.target) {
          this.routeRollbackPath = routeTransition.previous;
          try {
            await this.$router.replace(routeTransition.previous);
            if (this.$route.fullPath !== routeTransition.previous) {
              this.routeRollbackPath = null;
              this.$message.error('未能返回原成果地址，请先导出当前画布草稿。');
            }
          } catch (error) {
            this.routeRollbackPath = null;
            this.$message.error('未能返回原成果地址，请先导出当前画布草稿。');
          }
        }
        return;
      }
      this.draftSessionId = this.newDraftSession();
      // 新上下文从「没有未保存修改」开始：本机草稿要等读完之后由用户决定去留
      this.draftHadEdits = false;
      // 竞态守卫：两次 reload 并发时（前进/后退、重复进入），先发后至的旧响应
      // 会把 A 成果的数据装进 B 成果的 context，保存时即写错对象
      const seq = (this.reloadSeq = (this.reloadSeq || 0) + 1);
      this.destroyMap();
      this.context = readClassificationResultContext(window.location.search);
      this.result = null;
      this.revisions = [];
      this.compareFrom = null;
      this.compareTo = null;
      this.comparison = null;
      this.comparing = false;
      // 复核线索随成果一起复位；在途的线索响应按 reloadSeq 作废
      this.reviewSuspects = [];
      this.reviewActive = false;
      this.reviewLoading = false;
      this.topologyLoading = false;
      this.topologyReport = null;
      this.topologySnapshot = null;
      this.revisionsLoading = false;
      this.loadError = '';
      this.isDirty = false;
      this.setSelectedDrawIds([]);
      this.loading = true;
      // 切换成果时复位：在途旧保存/导出/合并/简化/回滚的 finally 不再清理新上下文的标志
      this.saving = false;
      this.exporting = false;
      this.merging = false;
      this.simplifying = false;
      this.rollbackPending = false;
      if (!this.context) {
        this.loading = false;
        this.loadError = '缺少有效的 project_id 或 result_id，无法打开分类成果。';
        return;
      }
      try {
        // 首屏只等成果详情（2026-11-23 P1）：详情才是画布的门控数据。此前
        // Promise.all 把详情与版本列表绑死，版本接口慢时骨架屏一直挂着
        const result = await getClassificationResult(this.context.projectId, this.context.resultId);
        if (seq !== this.reloadSeq || seq === -1) {
          // 过期响应（已被更新的 reload 或卸载取代）：丢弃，不覆盖新状态
          return;
        }
        this.result = result;
        this.activeClassCode = Number(result?.classes?.[0]?.class_code ?? 0);
        this.tileTemplate = resolveSecureTileTemplate(result?.map_manifest?.api_tile_url, global.BASEURL);
        // 关注范围（E1）：图斑 → ROI → manifest。ready_empty 成果没有图斑时按
        // ROI 判定覆盖，不再因"无图斑"直接不提示
        const manifestBounds = validBounds(result?.map_manifest?.bounds);
        this.coverageNotice = basemapCoverageNotice(
          resolveFocusBounds(result?.current_feature_collection, result?.roi_geometry, manifestBounds),
          manifestBounds,
        );
        // 版本列表 best-effort：不阻塞画布，失败单独提示。提示要过会话归属——
        // A 成果的失败提示不得弹到已切换的 B 成果上
        this.loadRevisions().catch(() => {
          if (seq !== this.reloadSeq || seq === -1) return;
          this.$message.warning('版本列表读取失败，可点击"重新加载"重试；不影响画布编辑。');
        });
      } catch (error) {
        if (seq !== this.reloadSeq) {
          return;
        }
        this.loadError = error?.message || '分类成果读取失败';
      } finally {
        if (seq === this.reloadSeq) {
          this.loading = false;
          // 地图初始化必须在 loading 落为 false 之后：编辑器主体（含地图容器）
          // 被 v-else-if="loading" 的骨架屏门控，loading=true 期间 $refs.mapContainer
          // 不存在，此前在 try 内 nextTick 时机初始化会静默早退——地图永不渲染
          // （2026-09-20 GUI 实测发现的 P1）
          await this.$nextTick();
          if (
            this.result &&
            !this.loadError &&
            isEditableVectorStatus(this.result.vector_status)
          ) {
            this.initializeMap();
          }
        }
      }
    },
    initializeMap() {
      if (!this.$refs.mapContainer || !this.result || this.map) return;
      const mapManifest = this.result.map_manifest || {};
      const bounds = validBounds(mapManifest.bounds);
      const center = bounds
        ? [(bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2]
        : FALLBACK_CENTER;
      const sources = {};
      const layers = [{ id: 'editor-background', type: 'background', paint: { 'background-color': '#edf3f1' } }];
      if (this.tileTemplate) {
        // 底图金字塔声明范围应用到 raster source（2026-10-31 审计 P2）：放大
        // 超过原生最大级别时 MapLibre 对最后可用级别过缩放渲染，而不是继续
        // 请求不存在的瓦片；不设 Map maxZoom，允许在有效源级别上继续放大
        sources.project_basemap = {
          type: 'raster',
          tiles: [this.tileTemplate],
          tileSize: 256,
          ...resolveTileZoomRange(mapManifest),
          // 底图的覆盖范围（清单 bounds = 底图资源登记的范围）同样交给 source：视野里超出覆盖
          // 的那部分不再逐格请求不存在的瓦片。地图渲染本来正常，但浏览器控制台每次打开都刷
          // 几十条 404（真实编辑测试一轮 192 条，2026-11-24 记录），范围里的瓦片照常请求
          ...(bounds ? { bounds } : {}),
        };
        layers.push({ id: 'project-basemap', type: 'raster', source: 'project_basemap', paint: { 'raster-opacity': 0.92 } });
      }
      const backendOrigin = new URL(global.BASEURL).origin;
      this.map = new Map({
        container: this.$refs.mapContainer,
        style: { version: 8, sources, layers },
        center,
        zoom: bounds ? 10 : FALLBACK_ZOOM,
        transformRequest: (url) => ({
          url,
          ...(url.startsWith(backendOrigin) ? { credentials: 'include' } : {}),
        }),
      });
      this.observeMapResize();
      this.map.on('load', async () => {
        if (!this.map) return;
        this.map.addControl(new NavigationControl(), 'top-left');
        // 顶点删除防护挂在真实入口（2026-11-23 P1）：工具栏删除按钮与画布上的 Delete/Backspace
        // （2026-11-24 起经容器 keydown 转到同一个 draw.trash()，见下）都汇到 direct_select.onTrash。
        // 此前只在地图容器 click 捕获阶段拦截：键盘完全绕过；且只判"面当前是否 ≤3 顶点"，四边形
        // Shift 选两个顶点再删除会整面被删；对 MultiPolygon 把环数当顶点数，合法删除被误拦
        this.draw = new MapboxDraw({
          displayControlsDefault: false,
          controls: { polygon: true, trash: true },
          userProperties: true,
          styles: drawStyles(),
          modes: {
            ...MapboxDraw.modes,
            direct_select: createGuardedDirectSelect(
              MapboxDraw.modes.direct_select,
              (blockers, geometry) => {
                // 选项必须放在第一个对象参数里：Element Plus 的 $message.warning(text, X)
                // 第二个参数是应用上下文(appContext)，传 { grouping } 会被当成上下文，
                // 消息组件渲染时抛 "Object prototype may only be an Object or null"——
                // 面被保住了，提示却弹不出来，看起来像删除按钮坏了
                // （2026-11-24 真实浏览器验收抓到；Node 单测用假处理器碰不到真实消息组件）。
                // grouping：连按 Delete 时同文案合并，不堆叠
                this.$message.warning({
                  message: describeVertexDeletionBlockers(blockers, geometry),
                  grouping: true,
                });
              },
            ),
            // 命中规则修正（2026-11-24）：库的"小面优先命中"从未生效，叠在一起或贴着边的
            // 图斑里点小图斑选中的常常是大图斑；真实成果默认视野下 57 个图斑只有 31 个能单独点中
            simple_select: createGuardedSimpleSelect(MapboxDraw.modes.simple_select),
            // 绘制中的删除按钮 / Delete / Backspace / Ctrl+Z 退回上一个顶点，而不是丢弃整个草稿
            draw_polygon: createStepBackDrawPolygon(MapboxDraw.modes.draw_polygon),
          },
        });
        this.map.addControl(this.draw, 'top-right');
        const drawButton = this.$refs.mapContainer.querySelector('.mapbox-gl-draw_polygon');
        if (drawButton) { drawButton.title = '绘制新图斑'; drawButton.setAttribute('aria-label', '绘制新图斑'); }
        const drawTrashControl = this.$refs.mapContainer.querySelector('.mapbox-gl-draw_trash');
        if (drawTrashControl) { drawTrashControl.title = '删除选中图斑或顶点；绘制时退回上一个点'; drawTrashControl.setAttribute('aria-label', drawTrashControl.title); }
        this.applyDrawPointVisibility('simple_select');
        this.hoveredDrawId = null;
        this.map.on('mousemove', (event) => {
          const layers = ['gl-draw-polygon-fill.hot', 'gl-draw-polygon-fill.cold'].filter((id) => this.map?.getLayer(id));
          if (!layers.length || !this.draw) return;
          const features = this.map.queryRenderedFeatures(event.point, { layers });
          this.setHoveredFeature(hoveredFeatureId(features, this.draw.getMode()));
        });
        this.map.on('mouseout', () => this.setHoveredFeature(null));
        const polygonButton = this.map.getContainer().querySelector('.mapbox-gl-draw_polygon');
        const trashButton = this.map.getContainer().querySelector('.mapbox-gl-draw_trash');
        if (polygonButton) { polygonButton.title = '绘制图斑'; polygonButton.setAttribute('aria-label', '绘制图斑'); }
        if (trashButton) { trashButton.title = '删除选中'; trashButton.setAttribute('aria-label', '删除选中'); }
        this.applyFillOpacity();
        // 顶点模式下没有选中顶点时，删除按钮与 Delete/Backspace 都是无操作（mapbox-gl-draw 1.5
        // 行为，2026-11 验收遗留）：没有效果也没有提示，用户以为删除坏了。这里给出引导。
        const guideTrashWithoutVertex = () => {
          if (!this.draw || this.draw.getMode() !== 'direct_select') return;
          const selectedPoints = this.draw.getSelectedPoints?.();
          const hasSelectedVertex = !!(selectedPoints && selectedPoints.features && selectedPoints.features.length);
          if (!hasSelectedVertex) {
            this.$message.info(
              '当前处于顶点编辑模式：请先点击选中某个顶点，删除按钮或 Delete 键才会移除该顶点；要删除整个面，请按 Esc 退出顶点编辑后单击选中面再删除',
            );
          }
        };
        // 注意必须挂容器捕获阶段：draw 控件自身的按钮 click 监听会拦截同元素上
        // 后注册的监听（浏览器实测 click 探针不触发），按钮上 addEventListener 是死代码。
        // 顶点删除防护在 direct_select.onTrash（见上），这里只负责引导提示。
        this.map.getContainer().addEventListener(
          'click',
          (e) => {
            if (!(e.target instanceof Element) || !e.target.closest('.mapbox-gl-draw_trash')) return;
            guideTrashWithoutVertex();
          },
          true,
        );
        // 画布上的按键统一在这里补齐。mapbox-gl-draw 自己的键盘处理只认 class 含 mapboxgl-canvas
        // 的目标，而这里是 MapLibre 的 maplibregl-canvas——Esc、Delete、Backspace 在画布上从来没
        // 有效果。Esc 于 2026-11-23 补齐；Delete/Backspace 于 2026-11-24 在真实成果上测出（此前
        // "Delete 键删除被拦且有说明"的验收结论是上一步按钮提示残留造成的假阳性）。
        // 删除走 draw.trash()：与工具栏删除按钮汇合到同一条入口，顶点删除防护对按键同样生效。
        // 只认以画布为目标的事件：焦点在按钮等处时按键不做删除。
        const TRASH_KEYS = new Set(['Delete', 'Backspace']);
        this.map.getContainer().addEventListener(
          'keydown',
          (e) => {
            if (!this.draw) return;
            if (e.key === 'Escape' && this.draw.getMode() === 'direct_select') {
              const selectedId = this.draw.getSelected?.()?.features?.[0]?.id;
              this.draw.changeMode('simple_select', selectedId != null ? { featureIds: [selectedId] } : {});
              this.drawMode = this.draw.getMode();
              return;
            }
            // 普通选择下 Esc 清除选中（库自带的键盘处理同样到不了这里）。必须传空对象：
            // 上游 onSetup 直接读 opts.featureIds，不传会抛 TypeError。
            // 已处于 simple_select 时库只静默改选中、不发 draw.selectionchange
            // （api.changeMode 的就近分支），本地选中态必须自己同步——否则地图上的高亮
            // 已经消失，工具栏仍显示"已选择"，点地类会改到一个不再选中的面
            if (e.key === 'Escape' && this.draw.getMode() === 'simple_select' && this.selectedDrawIds.length) {
              this.draw.changeMode('simple_select', {});
              this.setSelectedDrawIds(this.draw.getSelectedIds());
              return;
            }
            if (!TRASH_KEYS.has(e.key) || !(e.target instanceof HTMLCanvasElement)) return;
            e.preventDefault();
            guideTrashWithoutVertex();
            this.draw.trash();
          },
        );
        // ROI 边界叠加（2026-11-13 风险复盘）：此前绘制越界只能等保存 422 才暴露，现把矿山
        // 边界画在画布上；画完 / 拖完顶点后由后端校验并即时提示（见 handleDrawCreate）
        const roiGeometry = this.result?.roi_geometry;
        this.map.addSource('result-roi', {
          type: 'geojson',
          data: roiGeometry
            ? { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: roiGeometry }] }
            : emptyFeatureCollection(),
        });
        this.map.addLayer({
          id: 'result-roi-outline',
          type: 'line',
          source: 'result-roi',
          paint: { 'line-color': '#f43f5e', 'line-width': 1.5, 'line-dasharray': [3, 2] },
        });
        this.resetDrawing();
        this.drawMode = this.draw.getMode();
        this.map.on('draw.modechange', (event) => { this.drawMode = event.mode; });
        this.map.on('draw.modechange', () => this.setHoveredFeature(null));
        this.map.on('draw.modechange', (event) => {
          if (event.mode !== SKETCH_MODE && this.draw && this.history) this.syncHistoryState();
        });
        this.map.on('draw.create', this.handleDrawCreate);
        this.map.on('draw.update', this.handleDrawUpdate);
        this.map.on('draw.delete', this.handleDrawDelete);
        this.map.on('draw.selectionchange', this.handleSelectionChange);
        this.watchDisplayResolution();
        // 默认定位要放到接近影像原生分辨率（2026-12-03）：先等当年原始影像的分辨率（通常秒回、后端有缓存），
        // 最多等 2 秒；超时先按项目底图的原生级别定位
        const map = this.map;
        await Promise.race([this.loadSourceImagery(), new Promise((resolve) => setTimeout(resolve, 2000))]);
        if (map !== this.map) return;
        // 影像说明栏会改变地图高度，先完成 Vue 布局并同步 MapLibre 的画布尺寸。
        await this.$nextTick();
        if (map !== this.map) return;
        map.resize();
        this.fitToCurrentFeatures(bounds);
        // 误刷新 / 误关闭 / 崩溃之前留下的未保存修改存在本机：画布就绪后问用户要不要恢复
        this.offerDraftRestore(this.reloadSeq);
        // 从「智能复核」跳进来的：线索按已保存版本计算，恢复草稿与否都不影响它按 feature_id 定位
        this.startReviewMode();
      });
    },
    async loadSourceImagery() {
      // 绑定发起时的地图实例与成果：切换成果/卸载后晚到的响应直接丢弃
      const map = this.map;
      const resultId = this.context?.resultId;
      let meta;
      try {
        meta = await getClassificationSourceImagery(this.context.projectId, resultId);
      } catch (error) {
        meta = { available: false, year: this.result?.year, reason: error?.message || '读取失败' };
      }
      if (map !== this.map || resultId !== this.context?.resultId || !this.map) return;
      this.sourceImagery = meta;
      const spec = sourceImagerySpec(meta, global.BASEURL);
      if (!spec || this.map.getSource(SOURCE_IMAGERY_SOURCE_ID)) return;
      this.map.addSource(SOURCE_IMAGERY_SOURCE_ID, spec.source);
      // 插在项目底图之上、绘制图层之下，否则影像会盖住正在编辑的图斑
      this.map.addLayer(spec.layer, sourceImageryBeforeId(this.map.getStyle()?.layers));
      this.applySourceImageryVisibility();
      this.updateBeyondNative();
    },
    applySourceImageryVisibility() {
      if (!this.map || !this.map.getLayer(SOURCE_IMAGERY_LAYER_ID)) return;
      this.map.setLayoutProperty(
        SOURCE_IMAGERY_LAYER_ID, 'visibility', this.sourceImageryVisible ? 'visible' : 'none',
      );
      // 高清影像显示/隐藏后，画面上最细的图层变了，"是否超过原生分辨率"要重算
      this.updateBeyondNative();
    },
    // ---- 显示分辨率 vs 影像原生分辨率（2026-12-03）----
    zoomContext(latitude) {
      return {
        sourceImagery: this.sourceImagery,
        sourceImageryVisible: this.sourceImageryVisible && Boolean(this.map?.getLayer(SOURCE_IMAGERY_LAYER_ID)),
        basemapMaxZoom: this.tileTemplate ? this.result?.map_manifest?.max_zoom : null,
        latitude: latitude ?? this.map?.getCenter().lat,
      };
    },
    effectiveNativeMeters() {
      return effectiveMetersPerPixel(this.zoomContext());
    },
    // 原生分辨率取自哪一层（影像 / 底图）：提示文案据此说"影像"还是"底图"
    effectiveNativeLayer() {
      return effectiveResolution(this.zoomContext())?.layer;
    },
    updateBeyondNative() {
      if (!this.map) return;
      const native = this.effectiveNativeMeters();
      const beyond = isBeyondNative({ zoom: this.map.getZoom(), latitude: this.map.getCenter().lat, nativeMeters: native });
      const text = formatMeters(native);
      if (text !== this.nativeMetersText) this.nativeMetersText = text;
      if (beyond !== this.beyondNative) this.beyondNative = beyond;     // 只在变化时赋值，缩放过程中不触发重渲染
    },
    watchDisplayResolution() {
      this.map.on('zoom', () => this.updateBeyondNative());
    },
    // 画布尺寸跟随窗口和侧栏收起变化（2026-12-01）：布局改为撑满主区域后，画布不再有固定尺寸，
    // MapLibre 需要在容器变化时重排，否则画布位图停在初始大小、交互坐标错位
    observeMapResize() {
      if (typeof ResizeObserver === 'undefined') return;
      this.mapResizeObserver?.disconnect();
      this.mapResizeObserver = new ResizeObserver(() => {
        if (this.map) this.map.resize();
      });
      this.mapResizeObserver.observe(this.$refs.mapContainer);
    },
    // 编辑页高度 = 滚动容器（页面主区域）的可用高度减去编辑页顶部被平台栏占掉的部分。
    // 平台栏高度随窗口宽度变化，写固定扣除值会差出几十像素、让页面多出一截滚动（2026-12-01 实测）
    observeHostResize() {
      const host = this.$el?.closest?.('.main-ctx');
      if (!host || typeof ResizeObserver === 'undefined') return;
      this.hostResizeObserver?.disconnect();
      this.hostResizeObserver = new ResizeObserver(() => this.fitEditorHeight());
      this.hostResizeObserver.observe(host);
      this.fitEditorHeight();
    },
    fitEditorHeight() {
      const host = this.$el?.closest?.('.main-ctx');
      if (!host || !this.$el) return;
      const hostRect = host.getBoundingClientRect();
      const offsetTop = this.$el.getBoundingClientRect().top - hostRect.top + host.scrollTop;
      const available = host.clientHeight - offsetTop;
      if (available > 0) this.$el.style.height = `${Math.round(available)}px`;
    },
    togglePanel(name) {
      this.panelsHidden[name] = !this.panelsHidden[name];
    },
    destroyMap() {
      this.splitSession = null;
      // 待校验的 draw id 随画布一起作废，逐面的校验状态清空：切换成果或卸载后，
      // 旧成果的"超出 ROI"提示不得弹到新成果上（在途的响应回来时指纹对不上，自然判为过期）
      if (this.validationScheduler) this.validationScheduler.cancel();
      if (this.validationCoordinator) this.validationCoordinator.reset();
      if (this.simplifiedResults) this.simplifiedResults.clear();
      this.mapResizeObserver?.disconnect();
      this.mapResizeObserver = null;
      if (this.map) {
        this.map.remove();
      }
      this.map = null;
      this.draw = null;
      this.featureRows = [];
      this.featureSummaryCache.clear();
      this.tileTemplate = null;
      this.sourceImagery = null;
      this.drawMode = 'simple_select';
    },
    fitToCurrentFeatures(manifestBounds = null) {
      if (!this.map) return;
      const featureCollection = this.result?.current_feature_collection || emptyFeatureCollection();
      // 定位优先级与底图覆盖提示共用 resolveFocusBounds（E1）：图斑范围 → ROI 范围 →
      // manifest 范围。ready_empty 成果没有图斑时按 ROI（矿山边界）定位，
      // 不再回退到整张底图范围（看到整个云南，找不到矿山在哪）
      const contentBounds = resolveFocusBounds(featureCollection, this.result?.roi_geometry, null);
      const focus = contentBounds || (validBounds(manifestBounds) ? manifestBounds : null);
      if (!focus) return;
      // 定位完整成果范围，参考可见影像的显示分辨率；没有影像时退回底图。
      // 这是初始视野，用户仍可放大，超过原生分辨率时保留提示。
      // manifest 只是底图范围，保持原参数
      const fitOptions = { padding: 64, duration: 0 };
      const fitCamera = this.map.cameraForBounds([[focus[0], focus[1]], [focus[2], focus[3]]], fitOptions);
      const locateZoom = defaultLocateZoom({ ...this.zoomContext((focus[1] + focus[3]) / 2), fitZoom: fitCamera ? fitCamera.zoom : null });
      this.map.fitBounds(
        [[focus[0], focus[1]], [focus[2], focus[3]]],
        contentBounds
          ? { ...fitOptions, maxZoom: locateZoom === null ? 20 : locateZoom }
          : { padding: 64, maxZoom: 15, duration: 0 },
      );
      this.updateBeyondNative();
    },
    resetDrawing() {
      if (!this.draw || !this.result) return;
      // 画到一半的草稿也在重置之列。必须先结束绘制模式再 draw.set：直接 set 会把草稿
      // 从库里删掉，而绘制模式仍在引用它——之后点击没有反应、回车时草稿凭空消失
      // （2026-11-24 通读绘制库发现）。结束时够三个点的草稿会先成为新面，随即被下面的
      // 重置清掉；suppressDrawEvents 让这一步不弹提示、不记历史
      if (this.draw.getMode() === SKETCH_MODE) {
        this.suppressDrawEvents = true;
        try {
          this.draw.changeMode('simple_select', {});
        } finally {
          this.suppressDrawEvents = false;
        }
        this.drawMode = this.draw.getMode();
      }
      // 画布即将回到已保存的状态：之前排上、在途的校验都是对着被丢弃的编辑做的，一并作废，
      // 免得放弃修改之后才弹"超出 ROI"
      if (this.validationScheduler) this.validationScheduler.cancel();
      this.validationCoordinator.reset();
      this.simplifiedResults.clear();
      this.draw.set(this.result.current_feature_collection || emptyFeatureCollection());
      this.resetEditHistory();
      this.setSelectedDrawIds([]);
    },
    // 是否有画到一半的草稿（绘制模式进行中）
    isSketching() {
      return Boolean(this.splitSession) || (Boolean(this.draw) && this.draw.getMode() === SKETCH_MODE);
    },
    startSplit() {
      this.startGeometryReplacement('split');
    },
    startRedraw() {
      this.startGeometryReplacement('redraw');
    },
    startGeometryReplacement(kind) {
      if (!this.draw || !this.map || this.saving || this.merging || this.simplifying || this.isSketching() || this.selectedDrawIds.length !== 1) return;
      const feature = this.draw.get(this.selectedDrawIds[0]);
      if (!feature || feature.geometry?.type !== 'Polygon') {
        this.$message.warning('拆分和重画暂只支持单个 Polygon 图斑，多部件图斑请保持原样。');
        return;
      }
      this.splitSession = {
        kind,
        featureId: feature.id, snapshot: this.currentDrawJson(), revision: this.result.current_revision_no,
        resultId: this.context.resultId, seq: this.reloadSeq, points: [], parts: null, busy: false,
      };
      try {
        this.map.addSource('split-preview', {type:'geojson', data:emptyFeatureCollection()});
        this.map.addLayer({id:'split-preview-fill', type:'fill', source:'split-preview', filter:['==','$type','Polygon'], paint:{'fill-color':'#e96f16','fill-opacity':0.3}});
        this.map.addLayer({id:'split-preview-line', type:'line', source:'split-preview', paint:{'line-color':'#e33120','line-width':3}});
        this.map.addLayer({id:'split-preview-points', type:'circle', source:'split-preview', filter:['==','$type','Point'], paint:{'circle-radius':4,'circle-color':'#e33120','circle-stroke-color':'#ffffff','circle-stroke-width':1}});
      } catch (error) {
        this.cancelSplit();
        this.$message.error('无法启动几何预览，请重试。');
      }
    },
    addSplitPoint(event) {
      const session = this.splitSession;
      if (!session || session.busy || session.parts || !this.map) return;
      const rect = event.currentTarget.getBoundingClientRect();
      const coordinate = this.map.unproject([event.clientX - rect.left, event.clientY - rect.top]);
      session.points.push([coordinate.lng, coordinate.lat]);
      this.renderSplitOverlay();
    },
    renderSplitOverlay() {
      const session = this.splitSession;
      const source = this.map?.getSource('split-preview');
      if (!session || !source) return;
      const features = session.parts ? session.parts.map((part) => ({type:'Feature',properties:{},geometry:part.geometry})) : [];
      if (session.points.length >= 2) {
        const coordinates = session.kind === 'redraw' && session.points.length >= 3 ? [...session.points,session.points[0]] : session.points;
        features.push({type:'Feature',properties:{},geometry:{type:'LineString',coordinates}});
      }
      session.points.forEach((point) => features.push({type:'Feature',properties:{},geometry:{type:'Point',coordinates:point}}));
      source.setData({type:'FeatureCollection',features});
    },
    cancelSplit() {
      if (this.map) {
        ['split-preview-points','split-preview-line','split-preview-fill'].forEach((id) => { if (this.map.getLayer(id)) this.map.removeLayer(id); });
        if (this.map.getSource('split-preview')) this.map.removeSource('split-preview');
      }
      this.splitSession = null;
    },
    async finishSplitLine() {
      const session = this.splitSession;
      if (!session || session.busy || session.parts || session.points.length < (session.kind === 'redraw' ? 3 : 2)) return;
      const owns = () => this.splitSession === session && this.reloadSeq === session.seq && this.context?.resultId === session.resultId;
      const unchanged = () => this.result?.current_revision_no === session.revision && this.currentDrawJson() === session.snapshot;
      if (!unchanged()) { this.cancelSplit(); this.$message.warning('画布已改变，请重新开始几何编辑。'); return; }
      session.busy = true;
      try {
        const feature = this.draw.get(session.featureId);
        let candidate, originalArea, partsArea;
        if (session.kind === 'redraw') {
          const geometry = redrawGeometry(feature.geometry,session.points);
          candidate = prepareRedrawCandidate(this.draw.getAll(), session.featureId, geometry);
          originalArea = featureSummary(feature).area;
          partsArea = featureSummary(candidate.feature).area;
          candidate.parts = [candidate.feature];
        } else {
          const result = await splitClassificationGeometry(this.context.projectId, session.resultId, {
            geometry: feature.geometry, line: {type:'LineString',coordinates:session.points},
          });
          if (!owns()) return;
          if (!unchanged()) { this.cancelSplit(); this.$message.warning('画布已改变，请重新开始拆分。'); return; }
          if (result.outcome !== 'changed') { this.$message.warning('切割线未将图斑分开，请调整切线。'); return; }
          candidate = prepareSplitCandidate(this.draw.getAll(), session.featureId, result.geometries, createClientFeatureId);
          originalArea = result.original_area_m2;
          partsArea = result.areas_m2.reduce((total, area) => total + area, 0);
        }
        const report = await checkClassificationTopology(this.context.projectId, session.resultId, {
          base_revision_no: session.revision, feature_collection: buildEditableFeatureCollection(candidate.collection),
        });
        if (!owns()) return;
        if (!unchanged()) { this.cancelSplit(); this.$message.warning('画布已改变，请重新开始几何编辑。'); return; }
        session.parts = candidate.parts;
        session.originalArea = originalArea;
        session.partsArea = partsArea;
        session.lostArea = report.coverage.lost_area_m2;
        session.gainedArea = report.coverage.gained_area_m2;
        // 拆分、重画本身不会多出被重叠的土地，但拆分后的新编号会把历史重叠重新配对成 new；
        // 说法按服务端「是否落在已有重叠范围内」区分，不把编号变化说成新增重叠
        session.overlapText = describeOverlapAttention(report, this.formatTopologyArea) || '没有新增重叠';
        this.renderSplitOverlay();
      } catch (error) {
        if (owns()) this.$message.error(error?.details?.code === 'TOPOLOGY_CHECK_INCOMPLETE' ? this.topologyFailureMessage(error) : requestFailureReason(error, '几何预览失败，请重试。'));
      } finally {
        if (owns()) session.busy = false;
      }
    },
    applySplitPreview() {
      const session = this.splitSession;
      if (!session?.parts || session.busy) return;
      if (this.reloadSeq !== session.seq || this.context?.resultId !== session.resultId || this.result?.current_revision_no !== session.revision || this.currentDrawJson() !== session.snapshot) {
        this.cancelSplit(); this.$message.warning('画布已改变，请重新开始几何编辑。'); return;
      }
      const ids = [];
      try {
        this.applyCanvasChange(() => {
          this.draw.delete(session.featureId);
          session.parts.forEach((part) => { const id = session.kind === 'redraw' ? session.featureId : createClientFeatureId(); this.draw.add({...part,id}); ids.push(id); });
        });
      } catch (error) {
        this.$message.error('无法应用预览结果，原图斑已保留。');
        return;
      }
      this.validationCoordinator.removed([session.featureId]);
      this.validationCoordinator.backendValidated(ids);
      this.cancelSplit();
      this.changeDrawMode('simple_select', {featureIds:ids});
      this.setSelectedDrawIds(ids);
      this.recordMutation(session.kind === 'redraw' ? 'redraw' : 'split');
      this.$message.success(session.kind === 'redraw' ? '已替换图斑边界，保存后生成正式修订。' : '已拆分图斑，可分别选择改类；保存后生成正式修订。');
    },
    // 草稿没有地类、环也不闭合：读整幅画布（保存、导出草稿）之前必须先完成或取消绘制
    warnSketchInProgress() {
      this.$message.warning(this.splitSession ? '请先确认或取消几何预览，再保存或导出。' : '有正在绘制、还没完成的面：按回车或双击完成绘制，按 Esc 取消，然后再保存或导出');
    },
    setSelectedDrawIds(drawIds) {
      /* selectedDrawIds 的唯一写入口：同步刷新选中面的地类集合（合并按钮置灰依据） */
      this.selectedDrawIds = drawIds;
      this.syncSelectionClassCodes();
    },
    changeDrawMode(mode, options = {}) {
      setEditorMode(this.draw, mode, options, (current) => { this.drawMode = current; });
      this.setHoveredFeature(null);
    },
    setHoveredFeature(id) {
      if (!this.map || this.hoveredDrawId === id) return;
      this.hoveredDrawId = id;
      const hovered = id === null ? false : ['==', ['get', 'id'], id];
      for (const suffix of ['cold', 'hot']) {
        const layer = `gl-draw-lines.${suffix}`;
        if (!this.map.getLayer(layer)) continue;
        this.map.setPaintProperty(layer, 'line-color', ['case', ['==', ['get', 'active'], 'true'], '#f59e0b', hovered, '#ffffff', classColorExpression()]);
        this.map.setPaintProperty(layer, 'line-width', ['case', ['==', ['get', 'active'], 'true'], 3.5, hovered, 4, 2]);
      }
    },
    refreshFeatureRows() {
      if (!this.draw) { this.featureRows = []; return; }
      // 每次状态同步都会走到这里（顶点拖动时每秒几十次）：几何只算数字指纹，
      // 没变的图斑沿用同一个行对象，全都没变时连数组都不换——界面不会因此重绘
      const cache = this.featureSummaryCache;
      const next = new globalThis.Map();
      const features = this.draw.getAll().features;
      const rows = [];
      let unchanged = features.length === this.featureRows.length;
      features.forEach((feature, index) => {
        const label = feature.properties?.feature_id || String(feature.id);
        const classCode = feature.properties?.class_code;
        const key = `${label}\u0000${classCode}\u0000${geometryStamp(feature.geometry)}`;
        const cached = cache.get(feature.id);
        const row = cached?.key === key ? cached.row : featureSummary(feature);
        if (unchanged && this.featureRows[index] !== row) unchanged = false;
        next.set(feature.id, { key, row });
        rows.push(row);
      });
      this.featureSummaryCache = next;
      if (!unchanged) this.featureRows = rows;
    },
    className(code) {
      const definition = (this.result?.classes || []).find((item) => String(item.class_code) === String(code));
      return definition?.class_name_zh || definition?.class_name || '未知地类';
    },
    formatArea(area) { return Number(area || 0).toFixed(2); },
    formatTopologyArea(area) {
      const value = Number(area || 0);
      return value > 0 && value < 0.01 ? '<0.01' : value.toFixed(2);
    },
    topologyStatus(status) {
      return ({new:'新增重叠', increased:'扩大', changed:'位置改变', unchanged:'已有', reduced:'减少', removed:'消除'})[status] || status;
    },
    // 模板只能解析到组件自己的成员，import 进来的函数直接写在模板里是 undefined（2026-12-05 接手续办
    // 引入过这个回归：几何报告一有重叠行渲染就抛错，界面被整棵重新挂载，地图从页面上消失）。
    // 所以这里包成方法给模板用；test/editorTemplateBindings.test.mjs 守着这一类问题
    topologyRowLabel(item) {
      return overlapRowLabel(item, this.topologyStatus(item.status));
    },
    topologySummary(items) {
      const statuses = ['new', 'increased', 'changed', 'unchanged', 'reduced', 'removed'];
      return statuses.map((status) => `${this.topologyStatus(status)} ${items.filter((item) => item.status === status).length}`).join(' · ');
    },
    topologyFailureMessage(error) {
      const details = error?.details?.errors;
      if (!Array.isArray(details) || !details.length) return error?.message || '几何检查失败，请重试。';
      const first = details[0];
      const location = Number.isInteger(first.feature_index) ? `${first.source === 'base' ? '基准' : '候选'}第 ${first.feature_index + 1} 个图斑：` : '';
      const action = first.code === 'TOPOLOGY_TOO_COMPLEX' ? '请联系管理员检查成果复杂度。' :
        first.code === 'BASE_MISSING_ID' ? '请联系管理员检查基准成果编号。' : '请检查相应图斑后重试。';
      return `${location}${first.reason || first.code || '检查未完成'}。${action}`;
    },
    locateCoverage(kind) {
      if (!this.topologyReport || !this.draw) return;
      const ids = this.topologyReport.coverage[`${kind}_feature_ids`] || [];
      const indices = this.draw.getAll().features.map((feature, index) => ids.includes(feature.properties?.feature_id) ? index : null).filter((index) => index != null);
      this.locateTopology({candidate_feature_indices:indices, bounds:this.topologyReport.coverage[`${kind}_bounds`]});
    },
    locateTopologyPart(item, kind) {
      this.locateTopology({ ...item, bounds: item[`${kind}_bounds`] });
    },
    locateTopology(item) {
      if (!this.draw || this.isSketching()) return;
      if (this.currentDrawJson() !== this.topologySnapshot) {
        this.topologyReport = null;
        this.topologySnapshot = null;
        this.$message.warning('画布已改变，请重新检查几何。');
        return;
      }
      const features = this.draw.getAll().features;
      const ids = item.candidate_feature_indices.map((i) => i == null ? null : features[i]?.id).filter((id) => id != null);
      if (ids.length) {
        this.changeDrawMode('simple_select', { featureIds: ids });
        this.setSelectedDrawIds(ids);
      }
      const bounds = item.bounds;
      if (bounds && this.map) this.map.fitBounds([[bounds[0], bounds[1]], [bounds[2], bounds[3]]], { padding:60, maxZoom:21, duration:350 });
    },
    async inspectTopology() {
      if (!this.context || !this.result || !this.draw || this.topologyLoading || this.saving || this.isSketching()) return;
      const seq = this.reloadSeq;
      const resultId = this.context.resultId;
      const revision = this.result.current_revision_no;
      const snapshot = this.currentDrawJson();
      this.topologyLoading = true;
      try {
        const checked = await checkClassificationTopology(this.context.projectId, resultId, {
          base_revision_no: revision, feature_collection: buildEditableFeatureCollection(this.draw.getAll()),
        });
        if (this.reloadSeq !== seq || this.context?.resultId !== resultId) return;
        if (this.result.current_revision_no !== revision || this.currentDrawJson() !== snapshot || this.isSketching()) {
          this.$message.warning('检查期间画布已改变，请重新检查。');
          return;
        }
        this.topologyReport = checked;
        this.topologySnapshot = snapshot;
        this.topologyPage = 0;
      } catch (error) {
        if (this.reloadSeq === seq && this.context?.resultId === resultId) this.$message.error(this.topologyFailureMessage(error));
      } finally {
        if (this.reloadSeq === seq && this.context?.resultId === resultId) this.topologyLoading = false;
      }
    },
    locateDrawFeatures(selectedOnly) {
      if (!this.draw || !this.map || this.isSketching()) return;
      const bounds = resolveFocusBounds(locateCollection(this.draw, selectedOnly), null, null);
      if (bounds) this.map.fitBounds([[bounds[0], bounds[1]], [bounds[2], bounds[3]]], { padding: 60, maxZoom: 21, duration: 350 });
    },
    locateFeature(id) {
      if (!this.draw || this.isSketching()) return;
      let feature;
      try { feature = this.draw.get(id); } catch (_) { return; }
      if (!feature) return;
      this.changeDrawMode('simple_select', { featureIds: [id] });
      this.setSelectedDrawIds([id]);
      const bounds = resolveFocusBounds({ type: 'FeatureCollection', features: [feature] }, null, null);
      if (bounds && this.map) this.map.fitBounds([[bounds[0], bounds[1]], [bounds[2], bounds[3]]], { padding: 60, maxZoom: 21, duration: 350 });
    },
    navigateFeature(direction) {
      const rows = this.filteredFeatureRows;
      if (!rows.length) return;
      const index = rows.findIndex((row) => row.id === this.selectedDrawIds[0]);
      const next = index < 0 ? (direction < 0 ? rows.length - 1 : 0) : (index + direction + rows.length) % rows.length;
      this.locateFeature(rows[next].id);
    },
    // ── 复核线索导航（契约 §6.3）────────────────────────────────────────────
    // 入口：Miner「智能复核」→「去编辑器修订」。加载成果后重新向复核接口要线索，
    // 修订号与画布一致才启用；之后「上一处 / 下一处」在仍需处理的线索间循环，
    // 保存成功后按新版本重新筛查。线索与进度都只在内存里。
    async startReviewMode() {
      const context = readReviewContext(window.location.search);
      if (!context || !this.context || !this.draw) return;
      this.reviewThreshold = context.threshold;
      this.reviewLoading = true;
      const seq = this.reloadSeq;
      try {
        const outdated = context.revision !== null && context.revision !== this.result?.current_revision_no;
        if (outdated) this.$message.warning('成果版本已变化，将重新筛查当前版本，不定位旧复核线索。');
        const unverifiedFocus = Boolean(context.focus) && context.revision === null;
        if (unverifiedFocus) this.$message.warning('复核入口缺少版本信息，将筛查当前版本，不定位原线索。');
        await this.loadReviewSuspects({ seq, focus: outdated || unverifiedFocus ? null : context.focus, focusRevision: context.revision });
      } catch (error) {
        if (seq !== this.reloadSeq) return;
        this.reviewActive = false;
        this.$message.warning(error?.message || '复核线索读取失败，可继续手工编辑');
      } finally {
        if (seq === this.reloadSeq) this.reviewLoading = false;
      }
    },
    async loadReviewSuspects({ seq = this.reloadSeq, focus = null, focusRevision = null, announce = false } = {}) {
      const { projectId, resultId } = this.context || {};
      if (!projectId || !resultId) return false;
      const payload = await getClassificationQualityReview(projectId, resultId, this.reviewThreshold);
      // 切换成果 / 卸载后晚到的响应不落地
      if (seq !== this.reloadSeq || !this.result || !this.draw) return false;
      const suspects = bindReviewSuspects(payload, this.result.current_revision_no);
      if (!suspects) {
        this.reviewActive = false;
        this.$message.info('成果已有新版本，复核线索未启用；请重新加载后再试');
        return false;
      }
      this.reviewThreshold = payload.small_area_threshold_m2;
      this.reviewSuspects = suspects;
      this.reviewActive = true;
      this.leftTab = 'review';
      if (focus && !announce) {
        if (focusRevision !== this.result.current_revision_no) this.$message.warning('成果版本已变化，未定位旧复核线索。');
        else if (suspects.some((item) => item.featureId === focus)) this.locateFeatureLabel(focus);
        else this.$message.warning('原复核线索已不在当前列表，请从当前线索继续处理。');
      }
      if (announce) this.$message.success(`已按 V${this.result.current_revision_no} 重新筛查：${this.pendingReviewSuspects.length} 处细碎线索待处理`);
      return true;
    },
    stepReview(direction) {
      if (this.isSketching() || this.reviewLoading) return;
      const next = neighboringReviewSuspect(this.pendingReviewSuspects, this.selectedReviewFeatureId, direction);
      if (!next) {
        this.$message.info('复核线索都已处理；保存后按新版本重新筛查');
        return;
      }
      this.locateFeatureLabel(next.featureId);
    },
    // 复核线索是按已保存版本算的：有了新版本就重新筛查。失败只提示，不影响「已保存」这个事实
    refreshReviewAfterSave(stillOwnsState) {
      if (!this.reviewActive) return;
      const seq = this.reloadSeq;
      this.reviewLoading = true;
      this.loadReviewSuspects({ seq, announce: true })
        .catch((error) => {
          if (!stillOwnsState() || seq !== this.reloadSeq) return;
          this.$message.warning(error?.message || '复核线索重新筛查失败，可点击「重新加载」重试');
        })
        .finally(() => {
          if (seq === this.reloadSeq) this.reviewLoading = false;
        });
    },
    locateFeatureLabel(featureId) {
      const row = this.featureByLabel.get(featureId);
      if (row) this.locateFeature(row.id);
    },
    activateSelect() {
      if (!this.draw || this.saving || this.isSketching()) return;
      this.changeDrawMode('simple_select', { featureIds: this.selectedDrawIds });
    },
    activateDraw() {
      if (!this.draw || this.saving || this.isSketching()) return;
      this.changeDrawMode(SKETCH_MODE);
      this.setSelectedDrawIds([]);
      this.map?.getCanvas().focus();
    },
    deleteSelectedFeatures() {
      if (!this.draw || this.saving || this.isSketching() || !this.selectedDrawIds.length) return;
      const ids = [...this.selectedDrawIds];
      this.draw.delete(ids);
      this.drawMode = this.draw.getMode();
      this.validationCoordinator.removed(ids);
      this.simplifiedResults.retainOnly(new Set(this.canvasGeometryKeys().keys()));
      this.setSelectedDrawIds([]);
      this.recordMutation('delete');
    },
    applyDrawPointVisibility(mode) {
      const opacity = mode === 'simple_select' ? 0 : 1;
      for (const suffix of ['cold', 'hot']) {
        for (const layer of ['gl-draw-vertex-outer', 'gl-draw-vertex-inner', 'gl-draw-midpoint']) {
          const id = `${layer}.${suffix}`;
          if (this.map?.getLayer(id)) this.map.setPaintProperty(id, 'circle-opacity', opacity);
        }
      }
    },
    applyFillOpacity() {
      if (!this.map) return;
      for (const suffix of ['cold', 'hot']) {
        const id = `gl-draw-polygon-fill.${suffix}`;
        if (this.map.getLayer(id)) this.map.setPaintProperty(id, 'fill-opacity', this.outlineOnly ? 0 : this.fillOpacity);
      }
    },
    syncSelectionClassCodes() {
      // draw.get 对已不存在的要素会抛错，逐个安全读取
      const codes = new Set();
      this.selectedDrawIds.forEach((drawId) => {
        let feature = null;
        try {
          feature = this.draw?.get(drawId) || null;
        } catch (_) {
          feature = null;
        }
        const classCode = feature?.properties?.class_code;
        if (classCode !== undefined && classCode !== null) codes.add(classCode);
      });
      this.selectedClassCodes = [...codes];
    },
    // 「放弃全部修改」二次确认（E2-a，2026-11-23）：此前点按钮直接 resetDrawing()，
    // 无提示丢弃全部编辑。脏检查与按钮禁用条件不变，取消则不动。
    async discardAllEdits() {
      if (!this.isDirty || !this.draw) return;
      if (this.splitSession) return;
      const seq = this.reloadSeq;
      const confirmed = await this.$confirm(
        '将丢弃当前全部未保存的编辑（撤销栈也会一并清空），此操作无法恢复。',
        '放弃修改',
        { confirmButtonText: '放弃修改', cancelButtonText: '继续编辑', type: 'warning' },
      )
        .then(() => true)
        .catch(() => false);
      if (!confirmed) return;
      // 确认框打开期间可能已切换成果、或已不再有未保存修改：不得重置新上下文
      if (seq !== this.reloadSeq || !this.isDirty) return;
      this.resetDrawing();
    },
    currentDrawJson() {
      if (!this.draw) return '';
      return JSON.stringify(this.draw.getAll());
    },
    resetEditHistory() {
      this.history = createEditorHistory();
      this.history.reset(this.currentDrawJson());
      this.syncHistoryState();
    },
    syncHistoryState() {
      if (this.topologyReport && this.topologySnapshot !== this.currentDrawJson()) {
        this.topologyReport = null;
        this.topologySnapshot = null;
      }
      this.canUndo = Boolean(this.history?.canUndo);
      this.canRedo = Boolean(this.history?.canRedo);
      this.isDirty = Boolean(this.history?.isDirty(this.currentDrawJson()));
      if (!this.isSketching()) this.lastCompletedDrawJson = this.currentDrawJson();
      this.refreshFeatureRows();
      this.syncLocalDraft();
    },
    // 未保存的编辑随手存一份到本机（2026-12-01 使用人可靠性）：误刷新、误关闭标签页、
    // 浏览器崩溃之后重新打开同一成果可以恢复。有修改就防抖写入（0.5 秒内的连续改动合并成
    // 一次）；回到已保存状态（保存成功 / 放弃修改 / 撤销到底）立即清掉。
    // 注意只在该清的时候清：reloadResult 会直接把 isDirty 置 false 而不经过这里，之前排上的
    // 写入发现「没有修改」时什么都不做，草稿才留得下来供重新打开后恢复
    syncLocalDraft() {
      this.localDraftSaved = false;
      if (this.draftTimer) {
        clearTimeout(this.draftTimer);
        this.draftTimer = null;
      }
      const key = this.currentDraftKey();
      if (!key) return;
      if (this.isDirty) {
        this.draftHadEdits = true;
        this.draftTimer = setTimeout(() => {
          this.draftTimer = null;
          this.writeLocalDraft(key);
        }, 500);
      } else if (this.draftHadEdits) {
        // 只在「有过未保存修改 → 回到已保存」时清（保存成功 / 放弃修改 / 撤销到底）。
        // 刚打开成果时还没有过修改，不算：那时本机的草稿可能正是要恢复的
        this.draftHadEdits = false;
        this.draftWriteQueue = this.draftWriteQueue.then(() => clearEditDraft(key));
      }
    },
    currentDraftKey() {
      return this.context?.resultId ? sessionDraftKey(this.context.projectId, this.context.resultId, this.draftSessionId) : null;
    },
    async writeLocalDraft(key) {
      // 定时器触发时成果可能已切换、或已不再有未保存修改：那都不是这次要存的内容
      if (!this.isDirty || !this.draw || !this.result || key !== this.currentDraftKey()) return;
      const drawJson = completedDraftJson(this.isSketching(), this.lastCompletedDrawJson, this.currentDrawJson());
      if (!drawJson) return;
      const draft = {
        baseRevision: this.result.current_revision_no,
        drawJson,
        featureCount: JSON.parse(drawJson).features.length,
        updatedAt: Date.now(),
      };
      this.draftWriteQueue = this.draftWriteQueue.then(() => saveEditDraft(key, draft));
      const saved = await this.draftWriteQueue;
      if (saved && this.isDirty && key === this.currentDraftKey() && draft.baseRevision === this.result?.current_revision_no && drawJson === this.currentDrawJson()) this.localDraftSaved = true;
      if (!saved) this.$message.error('本机草稿保存失败，请先导出草稿 GeoJSON，避免未保存修改丢失。');
      return saved;
    },
    async flushLocalDraft() {
      if (this.draftTimer) {
        clearTimeout(this.draftTimer);
        this.draftTimer = null;
      }
      while (this.isDirty && this.draw && this.result) {
        const key = this.currentDraftKey();
        const snapshot = this.currentDrawJson();
        const revision = this.result.current_revision_no;
        if (!(await this.writeLocalDraft(key))) return false;
        if (key !== this.currentDraftKey()) return false;
        if (snapshot === this.currentDrawJson() && revision === this.result.current_revision_no) break;
      }
      return true;
    },
    // 打开成果时看本机有没有它的草稿。草稿基于的版本就是当前版本才恢复；成果已有新版本时
    // 不恢复（避免把旧版本上的修改盖到新版本上），只让用户下载留存
    async offerDraftRestore(seq) {
      const key = this.currentDraftKey();
      if (!key || !this.draw || !this.result || this.isDirty || this.isSketching()) return;
      const draw = this.draw;
      const baseline = this.currentDrawJson();
      const revision = this.result.current_revision_no;
      const unchanged = () => seq === this.reloadSeq && this.draw === draw && this.result?.current_revision_no === revision
        && !this.isDirty && !this.isSketching() && this.currentDrawJson() === baseline;
      const pauseIfEditing = () => {
        if (unchanged()) return false;
        if (seq === this.reloadSeq && this.draw === draw) this.$message.warning('画布已开始编辑，本机草稿仍保留；可重新加载成果后查看。');
        return true;
      };
      const drafts = await loadResultDrafts(this.context.projectId, this.context.resultId);
      if (pauseIfEditing()) return;
      if (!drafts) {
        this.$message.warning('无法读取本机草稿，请检查浏览器存储权限。');
        return;
      }
      for (const entry of drafts) {
        if (pauseIfEditing()) return;
        const draft = entry.draft;
        const action = decideDraftAction(draft, this.result.current_revision_no);
        const when = this.formatTime(draft.updatedAt);
        const countLabel = `${draft.featureCount ?? '?'} 个图斑`;
        const owner = entry.key === key ? '当前编辑会话' : '其他编辑会话或历史草稿';
        if (action === 'restore') {
          const choice = await this.$confirm(
            `发现${owner}于 ${when} 保存的未提交修改（基于 V${draft.baseRevision}，${countLabel}）。恢复到画布继续编辑？原草稿会保留，确认不再需要后可手动丢弃。`,
            '恢复未保存的修改',
            { confirmButtonText: '恢复修改', cancelButtonText: '丢弃草稿', distinguishCancelAndClose: true, type: 'warning', closeOnClickModal: false },
          ).then(() => 'restore', (reason) => reason);
          if (pauseIfEditing()) return;
          if (choice === 'restore') {
            // 来源会话可能仍在其他标签页编辑；恢复只复制，不自动删除其草稿。
            this.restoreLocalDraft(draft);
            return;
          }
          if (choice === 'cancel') await this.discardStoredDraft(entry.key, draft, seq);
          continue;
        }
        const choice = await this.$confirm(
          `${owner}于 ${when} 保存的草稿（${countLabel}）基于 V${draft.baseRevision}，成果当前已是 V${this.result.current_revision_no}。为避免覆盖新版本的修改，不直接恢复；可以下载成文件自行比对。`,
          '发现旧版本的草稿',
          { confirmButtonText: '下载草稿文件', cancelButtonText: '丢弃草稿', distinguishCancelAndClose: true, type: 'warning', closeOnClickModal: false },
        ).then(() => 'download', (reason) => reason);
        if (pauseIfEditing()) return;
        if (choice === 'cancel') await this.discardStoredDraft(entry.key, draft, seq);
        if (choice === 'download') this.downloadLocalDraft(draft);
      }
    },
    async discardStoredDraft(key, draft, seq) {
      const confirmed = await this.$confirm(
        '这份草稿可能来自另一个仍在编辑的标签页。删除后无法恢复，确定删除吗？',
        '删除本机草稿',
        { confirmButtonText: '删除草稿', cancelButtonText: '保留草稿', type: 'warning' },
      ).then(() => true, () => false);
      if (seq !== this.reloadSeq) return;
      if (confirmed) {
        const result = await clearEditDraftIfUnchanged(key, draft);
        if (result === 'changed') this.$message.warning('草稿已变化，未删除。请重新打开成果后再检查。');
        if (result === 'failed') this.$message.error('本机草稿删除失败，请检查浏览器存储权限。');
      }
    },
    // 把本机草稿放回画布；成功返回 true。调用方据此决定这份草稿是否归当前会话
    restoreLocalDraft(draft) {
      if (this.isDirty || this.isSketching()) {
        this.$message.warning('画布已有未保存内容，本机草稿未恢复。');
        return false;
      }
      let featureCollection;
      try {
        featureCollection = JSON.parse(draft.drawJson);
      } catch (error) {
        this.$message.error('本机草稿已损坏，无法恢复');
        return false;
      }
      if (!featureCollection || !Array.isArray(featureCollection.features)) {
        this.$message.error('本机草稿内容不完整，无法恢复');
        return false;
      }
      this.suppressDrawEvents = true;
      try {
        this.draw.set(featureCollection);
      } finally {
        this.suppressDrawEvents = false;
      }
      // 已保存版本仍是编辑基线：撤销可以一路退回已保存的状态
      this.editGeneration += 1;
      this.history.record('edit', this.currentDrawJson(), Date.now());
      this.syncHistoryState();
      this.setSelectedDrawIds([]);
      this.$message.success('已恢复未保存的修改；确认无误后请点击「保存新版本」');
      return true;
    },
    downloadLocalDraft(draft) {
      let collection;
      try {
        collection = buildEditableFeatureCollection(JSON.parse(draft.drawJson));
      } catch (error) {
        this.$message.error('草稿矢量数据无效，无法下载');
        return;
      }
      saveBlobAsFile(
        new Blob([JSON.stringify(collection)], { type: 'application/geo+json' }),
        draftExportFilename(this.context.resultId, draft.baseRevision),
      );
    },
    recordMutation(kind = 'edit') {
      if (!this.history) return;
      this.setHoveredFeature(null);
      this.editGeneration += 1;
      this.history.record(kind, this.currentDrawJson(), Date.now());
      this.syncHistoryState();
    },
    undoLastEdit() {
      if (!this.draw) return;
      if (this.splitSession) {
        if (this.splitSession.busy) return;
        if (this.splitSession.parts || !this.splitSession.points.length) this.cancelSplit();
        else { this.splitSession.points.pop(); this.renderSplitOverlay(); }
        return;
      }
      // 绘制进行中：撤销 = 退回刚放置的顶点（GIS 惯例），草稿已空则退出绘制。
      // 这里绝不能 draw.set()：草稿会被删出库而绘制模式仍在引用它（见 resetDrawing）
      if (this.draw.getMode() === SKETCH_MODE) {
        this.draw.trash();
        return;
      }
      if (!this.history?.canUndo) return;
      const previous = this.history.undo(this.currentDrawJson());
      if (!previous) return;
      this.replaceCanvas(JSON.parse(previous));
      this.syncHistoryState();
    },
    redoLastEdit() {
      if (this.splitSession) return;
      // 绘制进行中重做没有意义，也不能 draw.set()（同撤销）
      if (!this.draw || this.draw.getMode() === SKETCH_MODE || !this.history?.canRedo) return;
      const next = this.history.redo(this.currentDrawJson());
      if (!next) return;
      this.replaceCanvas(JSON.parse(next));
      this.syncHistoryState();
    },
    // 程序化替换整幅画布（撤销 / 重做）。draw.set() 不发 draw 事件，所以在这里对比替换前后：
    // 几何变了的面重新送后端校验，已经不在画布上的面不再跟踪
    replaceCanvas(featureCollection) {
      const before = this.canvasGeometryKeys();
      const selected = this.draw.getSelected().features;
      this.suppressDrawEvents = true;
      try {
        this.draw.set(featureCollection);
      } finally {
        this.suppressDrawEvents = false;
      }
      const after = this.canvasGeometryKeys();
      this.simplifiedResults.retainOnly(new Set(after.keys()));
      this.validationCoordinator.canvasReplaced(before, after);
      const ids = survivingSelection(selected, this.draw.getAll().features);
      this.changeDrawMode('simple_select', { featureIds: ids });
      this.setSelectedDrawIds(ids);
    },
    handleKeydown(event) {
      if (!this.draw) return;
      const target = event.target;
      const editing = !!target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable || Boolean(target.closest?.('[contenteditable="true"]')));
      const dialog = Boolean(document.querySelector('.el-message-box, .el-dialog[aria-modal="true"]'));
      const action = shortcutAction(event, { editing, dialog, sketching: this.isSketching() });
      if (action === 'save') {
        event.preventDefault();
        if (this.isDirty && !this.saving) this.saveDrawing();
      } else if (action === 'undo') {
        if (this.saving) return;
        event.preventDefault();
        this.undoLastEdit();
      } else if (action === 'redo') {
        if (this.saving) return;
        event.preventDefault();
        this.redoLastEdit();
      }
    },
    selectClass(classCode) {
      // 保存在途时冻结改类入口：请求体与响应数据对应的是发出瞬间的画布，
      // 此时改类会被响应覆盖（2026-10-31 审计 P1）；绘制类手势无法干净冻结，
      // 由 saveDrawing 的代次+提交快照双比对兜底保留
      if (this.saving) return;
      if (this.splitSession) return;
      if (!this.draw || !this.selectedDrawIds.length) {
        this.activeClassCode = classCode;
        return;
      }
      this.selectedDrawIds.forEach((drawId) => {
        this.draw.setFeatureProperty(drawId, 'class_code', classCode);
      });
      // 批量改类后选中面地类必然一致：同步刷新，解除合并按钮的"异类置灰"
      this.syncSelectionClassCodes();
      this.recordMutation('properties');
    },
    handleDrawCreate(event) {
      // 防御位：mapbox-gl-draw 1.5.1 默认 suppressAPIEvents:true，编程式 set/add/delete
      // 本就不触发事件；此标志为未来升级关闭该默认时的防护
      if (this.suppressDrawEvents) return;
      event.features.forEach((feature) => {
        this.draw.setFeatureProperty(feature.id, 'class_code', this.activeClassCode);
        this.draw.setFeatureProperty(feature.id, 'feature_id', createClientFeatureId());
      });
      this.recordMutation('create');
      this.queueGeometryValidation(event.features, VALIDATION_ACTION_CREATE);
    },
    handleDrawUpdate(event) {
      // 事件参数必须接收（2026-11-23 修复）：此前缺参，body 引用 event 抛
      // ReferenceError，顶点拖动的 ROI 即时警告从未生效（P2-1）
      if (this.suppressDrawEvents) return;
      this.recordMutation('vertex');
      this.queueGeometryValidation(event?.features, VALIDATION_ACTION_UPDATE);
    },
    // 此刻画布上这个面的几何指纹；面已不在（或取不到）时为 null
    liveGeometryKey(drawId) {
      try {
        return geometryKey(this.draw?.get(drawId)?.geometry || null);
      } catch (_) {
        return null;
      }
    },
    // 画布上每个面的几何指纹（draw id → 指纹）
    canvasGeometryKeys() {
      return geometryKeysOf(this.draw?.getAll?.());
    },
    // 编辑完成后的权威校验：合法性（是否超出矿山边界、几何是否有效）由后端几何引擎判定，
    // 与保存共用同一个判定函数，前端不再自带任何几何算法。这里只把本次事件里的面记为「校验中」，
    // 防抖后一次性送出
    queueGeometryValidation(features, action) {
      const drawIds = (Array.isArray(features) ? features : [])
        .map((feature) => feature?.id)
        .filter((drawId) => drawId !== undefined && drawId !== null);
      this.validationCoordinator.edited(drawIds, action);
    },
    // 调度器的 validate：按 draw id 取此刻的几何发请求。期间已被删除的 id 跳过；一个都不剩就不发
    // 请求（返回 null）。返回 { ids, items, snapshots }：snapshots 是每个面送审时的几何指纹，
    // 协调器据此判断结论是否过期。请求失败不在这里吞掉：把送审的面挂在错误上原样抛出，
    // 由 onFailure 记为「未确认」
    async validateDrawGeometries(drawIds) {
      // 归属检查的参照（与 loadRevisions / saveDrawing 同构）：发出瞬间捕获会话代次与成果，
      // 返回后不一致即没有结论——A 成果的提示不得弹到已切换的 B 成果上
      const sessionSeq = this.reloadSeq;
      const { projectId, resultId } = this.context || {};
      const ids = [];
      const geometries = [];
      const snapshots = [];
      (drawIds || []).forEach((drawId) => {
        let geometry = null;
        try {
          geometry = this.draw?.get(drawId)?.geometry || null;
        } catch (_) {
          geometry = null;
        }
        const key = geometryKey(geometry);
        if (key === null) return;
        ids.push(drawId);
        snapshots.push(key);
        geometries.push({ type: geometry.type, coordinates: geometry.coordinates });
      });
      if (!ids.length) return null;
      const sent = { ids, snapshots, sessionSeq };
      try {
        const payload = await validateClassificationGeometries(projectId, resultId, geometries);
        if (
          sessionSeq !== this.reloadSeq
          || sessionSeq === -1
          || this.context?.projectId !== projectId
          || this.context?.resultId !== resultId
        ) {
          return null;
        }
        // 接口返回的是 { items } 而不是数组；结论必须与送审的面一一对应、每一项都是后端结论的形状才采用
        // （见 matchVerdicts）。对不上是「没有取得结论」，不是合法也不是非法——按失败上报，记为未确认
        const items = matchVerdicts(payload, ids);
        if (!items) throw protocolError('校验服务返回的数据与送审的面对不上');
        return { ids, items, snapshots };
      } catch (error) {
        error.validation = sent;
        throw error;
      }
    },
    // 调度器的 onFailure：这一批没取得结论（断网、超时、后端 404 / 500、响应格式异常）。
    // 切换成果后旧成果的失败不提示；送审之后又被改过的面，协调器按指纹判为过期、不记「未确认」
    // （它的新一次校验已经在路上）
    reportValidationFailure({ ids, snapshots, error }) {
      const sessionSeq = error?.validation?.sessionSeq ?? this.reloadSeq;
      if (sessionSeq !== this.reloadSeq || this.reloadSeq === -1) return;
      // 发请求之前就出错时没有送审指纹：按此刻的几何记
      const sent = snapshots.every((key) => key !== undefined) ? snapshots : ids.map((id) => this.liveGeometryKey(id));
      this.validationCoordinator.failed({ ids, snapshots: sent, error });
    },
    handleDrawDelete(event) {
      if (this.suppressDrawEvents) return;
      // 被删掉的面不再跟踪校验状态，也不再到「已是简化结果」里找
      this.validationCoordinator.removed((event?.features || []).map((feature) => feature.id));
      this.simplifiedResults.retainOnly(new Set(this.canvasGeometryKeys().keys()));
      this.setSelectedDrawIds([]);
      this.recordMutation('delete');
    },
    handleSelectionChange(event) {
      this.setSelectedDrawIds((event.features || []).map((feature) => feature.id));
    },
    // 请求发出时记下的那个面，此刻是否还在画布上且几何没变：在则返回画布上的现状，否则 null
    unchangedLiveFeature(feature) {
      let live = null;
      try {
        live = this.draw?.get(feature.id) || null;
      } catch (_) {
        live = null;
      }
      return live && sameGeometry(live.geometry, feature.geometry) ? live : null;
    },
    // 在不发 draw 事件的前提下改动画布（合并、简化）。改动过程中抛错就把画布恢复成改动前的样子：
    // 不留「新面加上了、旧面还没删」这种半完成状态，撤销栈与画布保持一致。
    // mutate 收到一个函数，用它取改动之后的画布指纹
    applyCanvasChange(mutate) {
      const before = this.currentDrawJson();
      this.suppressDrawEvents = true;
      try {
        mutate(() => this.canvasGeometryKeys());
      } catch (error) {
        try {
          this.draw.set(JSON.parse(before));
        } catch (_) {
          // 恢复也失败了就不再二次抛出：原始错误更要让用户看到
        }
        throw error;
      } finally {
        this.suppressDrawEvents = false;
      }
    },
    // 合并（2026-11-24 起走后端）：合并由后端几何引擎完成，结果一定通过了保存同款校验，
    // 前端不再做结构 / 有效性判定
    async mergeSelectedFeatures() {
      if (!this.draw || this.selectedDrawIds.length < 2 || this.merging) return;
      if (this.splitSession) return;
      const selected = this.selectedDrawIds
        .map((id) => {
          try {
            return this.draw.get(id);
          } catch (_) {
            return null;
          }
        })
        .filter((feature) => feature && POLYGON_GEOMETRY_TYPES.has(feature.geometry?.type));
      if (selected.length < 2) {
        this.$message.warning('选中的可合并面不足两个');
        return;
      }
      const classCodes = new Set(selected.map((feature) => feature.properties?.class_code));
      if (classCodes.size > 1) {
        this.$message.warning('仅支持合并同地类的面；不同地类请分别合并');
        return;
      }
      // 合并腿上下文守卫（与保存 / 导出腿同构）：请求期间切换成果，旧成果的响应不得动画布、不提示
      const seq = this.reloadSeq;
      const mergeResultId = this.context?.resultId;
      const stillOwnsState = () => this.reloadSeq === seq && this.context?.resultId === mergeResultId;
      this.merging = true;
      try {
        // 响应必须带一个结构正确的面：被代理改写或截断的响应按失败处理，画布一个面都不动
        const merged = parseUnionResponse(await unionClassificationGeometries(
          this.context.projectId,
          mergeResultId,
          selected.map((feature) => feature.geometry),
        ));
        if (!stillOwnsState()) return;
        if (!canApplyMerge(this.draw)) {
          this.$message.warning('合并期间开始了绘制，本次没有合并；完成或取消绘制后请重试');
          return;
        }
        // 请求期间画布没有冻结：所选的面里任何一个被拖动、删除或被撤销 / 重做换掉，
        // 合并结果对应的都是旧几何——不套用，免得覆盖刚做的修改
        const live = selected.map((feature) => this.unchangedLiveFeature(feature));
        if (live.some((feature) => !feature)) {
          this.$message.warning('合并期间所选的面已被修改，本次没有合并；请确认后重试');
          return;
        }
        // 地类取此刻画布上的值（请求期间可能改过类），同地类的前提对着现状再核一次
        const liveClassCodes = new Set(live.map((feature) => feature.properties?.class_code));
        if (liveClassCodes.size > 1) {
          this.$message.warning('仅支持合并同地类的面；不同地类请分别合并');
          return;
        }
        const classCode = live[0].properties?.class_code ?? this.activeClassCode;
        const mergedDrawId = createClientFeatureId();
        this.applyCanvasChange((afterKeys) => {
          // 先 add 后 delete：add 失败（无效几何）时原图不被破坏
          this.draw.add({
            type: 'Feature',
            id: mergedDrawId,
            properties: { class_code: classCode, feature_id: createClientFeatureId() },
            geometry: merged,
          });
          this.draw.delete(selected.map((feature) => feature.id));
          // 被合并掉的面不再跟踪；合并出来的面后端已经校验过
          this.simplifiedResults.retainOnly(new Set(afterKeys().keys()));
          this.validationCoordinator.removed(selected.map((feature) => feature.id));
          this.validationCoordinator.backendValidated([mergedDrawId]);
        });
        this.changeDrawMode('simple_select', { featureIds: [mergedDrawId] });
        this.setSelectedDrawIds([mergedDrawId]);
        this.recordMutation('merge');
        this.$message.success(`已合并为 1 个面（原 ${selected.length} 个）`);
      } catch (error) {
        if (!stillOwnsState()) return;
        this.$message.error(`合并失败：${requestFailureReason(error, MERGE_FAILURE_FALLBACK)}`);
      } finally {
        // 上下文已被更新的 reload 接管时 merging 由该 reload 复位，这里不动
        if (stillOwnsState() || this.reloadSeq === -1) {
          this.merging = false;
        }
      }
    },
    // 消除锯齿（2026-11-24 起走后端）：简化与「简化后是否仍合法、面积和形态变化是否在精度门槛内」
    // 都由后端完成，changed 的结果一定通过了保存同款校验；前端只按 outcome 替换画布，不做任何几何判定。
    // 容差由后端按影像像元与图斑面积决定
    async simplifySelectedFeatures() {
      if (!this.draw || !this.selectedDrawIds.length || this.simplifying) return;
      if (this.splitSession) return;
      const selected = this.selectedDrawIds
        .map((id) => {
          try {
            return this.draw.get(id);
          } catch (_) {
            return null;
          }
        })
        .filter((feature) => feature && POLYGON_GEOMETRY_TYPES.has(feature.geometry?.type));
      if (!selected.length) {
        this.$message.info('选中面的边缘已足够平滑');
        return;
      }
      // 接口不保证幂等：对同一个面再简化一次，约 5% 的面还会变，偏差会叠上去。
      // 仍是上次简化返回的几何、之后没被修改的面不重复提交
      const targets = selected.filter((feature) => !this.simplifiedResults.isFreshResult(feature));
      const alreadySimplified = selected.length - targets.length;
      if (!targets.length) {
        this.$message.info(simplifyMessages(summarizeSimplify([]), { alreadySimplified })[0].text);
        return;
      }
      // 简化腿上下文守卫（同上）
      const seq = this.reloadSeq;
      const simplifyResultId = this.context?.resultId;
      const stillOwnsState = () => this.reloadSeq === seq && this.context?.resultId === simplifyResultId;
      this.simplifying = true;
      try {
        const simplified = await simplifyClassificationGeometries(
          this.context.projectId,
          simplifyResultId,
          targets.map((feature) => feature.geometry),
        );
        if (!stillOwnsState()) return;
        if (!canApplyMerge(this.draw)) {
          this.$message.warning('简化期间开始了绘制，本次没有简化；完成或取消绘制后请重试');
          return;
        }
        // 返回项必须与送审的面一一对应、每一项都是后端会给的形状；对不上整次按失败处理，画布一个面都不动
        const items = parseSimplifyResponse(simplified, targets.length);
        // 请求期间这个面被拖动、删除或被撤销 / 重做换掉：结论对应的是旧几何，不套用
        let changedMeanwhileCount = 0;
        const applied = [];
        items.forEach((item, index) => {
          if (item.outcome !== 'changed') return;
          const live = this.unchangedLiveFeature(targets[index]);
          if (live) applied.push({ live, geometry: item.geometry });
          else changedMeanwhileCount += 1;
        });
        if (applied.length) {
          this.applyCanvasChange((afterKeys) => {
            const newIds = [];
            // changed → 用后端给的几何替换原面（properties 原样保留）；先 add 后 delete。
            // rejected / unchanged 的面不动
            applied.forEach(({ live, geometry }) => {
              const newId = createClientFeatureId();
              this.draw.add({ type: 'Feature', id: newId, properties: live.properties, geometry });
              this.draw.delete(live.id);
              this.simplifiedResults.remember(newId, geometry);
              newIds.push(newId);
            });
            this.simplifiedResults.retainOnly(new Set(afterKeys().keys()));
            // 被替换掉的面不再跟踪；简化的结果后端已经校验过，其余面的跟踪状态不变
            this.validationCoordinator.removed(applied.map(({ live }) => live.id));
            this.validationCoordinator.backendValidated(newIds);
          });
          this.setSelectedDrawIds([]);
          this.recordMutation('simplify');
        }
        simplifyMessages(summarizeSimplify(items), { changedMeanwhile: changedMeanwhileCount, alreadySimplified })
          .forEach(({ type, text }) => this.$message[type](text));
      } catch (error) {
        if (!stillOwnsState()) return;
        this.$message.error(`简化失败：${requestFailureReason(error, '几何服务暂时不可用')}`);
      } finally {
        // 上下文已被更新的 reload 接管时 simplifying 由该 reload 复位，这里不动
        if (stillOwnsState() || this.reloadSeq === -1) {
          this.simplifying = false;
        }
      }
    },
    async saveDrawing() {
      if (!this.context || !this.result || !this.draw || this.saving) return;
      if (this.isSketching()) {
        this.warnSketchInProgress();
        return;
      }
      let featureCollection;
      try {
        featureCollection = buildEditableFeatureCollection(this.draw.getAll());
      } catch (error) {
        this.$message.error(error?.message || '待保存的矢量数据无效');
        return;
      }
      // 保存腿上下文守卫（P1-6，与加载腿 reloadSeq 同构）：保存 A 期间切到 B，
      // A 的响应回来不得覆盖 B 的基准版本号/画布/编辑基线；服务端已写入 A 是
      // 合法状态（按 base_revision_no 乐观锁提交），只是不再动本地 UI
      const seq = this.reloadSeq;
      const savedResultId = this.context.resultId;
      // 保存竞态双比对（2026-10-31 审计 P1）：提交快照取自请求发出瞬间；
      // editGeneration 覆盖已 record 的手势，而顶点拖拽等未结束手势的
      // draw.update 要到鼠标释放才发出、代次可能未变，需快照比对兜底
      const submittedDrawJson = this.currentDrawJson();
      const editSeq = this.editGeneration;
      // 保存 422 定位用（E2-d）：后端 details.feature_index 是提交 FC 的 0 起下标，
      // 与 draw.getAll().features 同序——记下提交瞬间各下标对应的画布要素 id，
      // 保存期间画布若有增删，按 id 仍能找回出错的那个面
      const submittedDrawIds = this.draw.getAll().features.map((feature) => feature.id);
      // 保存提交边界（2026-10-31 复审 P2）：提交后的首个 vertex 手势不得被
      // coalesce 窗口合并进提交前手势，否则历史栈中没有保存边界快照，
      // markSaved 只能退化清栈，保存期间的修改无法撤销
      const baseRevision = this.result.current_revision_no;
      this.saving = true;
      const stillOwnsState = () =>
        this.reloadSeq === seq && this.context?.resultId === savedResultId;
      let saveStarted = false;
      try {
        const confirmEmpty = !featureCollection.features.length &&
          Boolean(this.result.current_feature_collection?.features.length);
        if (confirmEmpty) {
          const confirmed = await this.$confirm(
            '保存后将清空该成果的全部图斑，历史版本仍可查看。确定清空吗？',
            '清空成果',
            { confirmButtonText: '确定清空', cancelButtonText: '取消', type: 'warning' },
          ).then(() => true, () => false);
          if (!confirmed || !stillOwnsState() || this.result.current_revision_no !== baseRevision ||
              this.editGeneration !== editSeq || this.currentDrawJson() !== submittedDrawJson) return;
        }
        const checked = await checkClassificationTopology(this.context.projectId, savedResultId, {
          base_revision_no: baseRevision,
          feature_collection: featureCollection,
          ...(confirmEmpty ? { confirm_empty: true } : {}),
        });
        if (!stillOwnsState()) return;
        if (this.result.current_revision_no !== baseRevision || this.editGeneration !== editSeq ||
            this.currentDrawJson() !== submittedDrawJson || this.isSketching()) {
          this.$message.warning('检查期间画布已改变，请重新保存。');
          return;
        }
        this.topologyReport = checked;
        this.topologySnapshot = submittedDrawJson;
        this.topologyPage = 0;
        const newOverlaps = checked.overlaps.filter((item) => ['new', 'increased', 'changed'].includes(item.status));
        const lostArea = Number(checked.coverage.lost_area_m2 || 0);
        if (newOverlaps.length || lostArea > 0) {
          // 重叠的说法区分「真新增」与「编号变化」（拆分、合并后历史重叠改挂到新编号），覆盖减少单独说
          const overlapText = describeOverlapAttention(checked, this.formatTopologyArea);
          const coverageText = lostArea > 0 ? `覆盖减少 ${this.formatTopologyArea(lostArea)} m²。` : '';
          const confirmed = await this.$confirm(
            `${overlapText ? `${overlapText}。` : ''}${coverageText}可先查看几何检查结果并处理；是否继续保存？`,
            '几何变化确认',
            { confirmButtonText:'继续保存', cancelButtonText:'返回处理', type:'warning' },
          ).then(() => true, () => false);
          if (!confirmed || !stillOwnsState()) return;
          if (this.result.current_revision_no !== baseRevision || this.editGeneration !== editSeq ||
              this.currentDrawJson() !== submittedDrawJson || this.isSketching()) {
            this.$message.warning('确认期间画布已改变，请重新保存。');
            return;
          }
        }
        this.history.markSubmitBoundary();
        saveStarted = true;
        const saved = await saveCheckedClassificationRevision(this.context.projectId, savedResultId, {
          base_revision_no: baseRevision,
          feature_collection: featureCollection,
          ...(confirmEmpty ? { confirm_empty: true } : {}),
          confirm_new_overlap: newOverlaps.length > 0,
          topology_fingerprint: checked.fingerprint,
        });
        if (!stillOwnsState()) return;
        this.result.current_feature_collection = saved.feature_collection;
        this.result.current_revision_no = saved.current_revision_no;
        if (this.editGeneration !== editSeq || this.currentDrawJson() !== submittedDrawJson) {
          // 保存期间画布又有新修改：保留画布与本地手势（含未结束手势），
          // 仅把已落库快照登记为新基线（撤销不得穿越保存边界），提示再次保存
          // 服务端为提交时的新面（client-*）分配了正式 manual-* ID（既有 ID
          // 保留、逐要素按提交顺序规范化）——必须同步到画布与历史快照，否则
          // 再次保存会把同一面当新面，破坏跨版本图斑追踪（2026-10-31 复审 P2）
          const assignedIds = buildAssignedFeatureIdMap(featureCollection, saved.feature_collection);
          if (assignedIds.size) {
            this.applyFeatureIdMap(assignedIds);
            this.history.migrateIds(assignedIds);
          }
          this.lastCompletedDrawJson = rewriteFeatureCollectionJson(this.lastCompletedDrawJson, assignedIds);
          this.history.markSaved(rewriteFeatureCollectionJson(submittedDrawJson, assignedIds));
          this.syncHistoryState();
          // 保存期间没再改过的面，后端已经在保存时认可了它们：还在「校验中」或「未确认」的据此记为合法
          this.validationCoordinator.savedUnchanged(geometryKeysOf(JSON.parse(submittedDrawJson)));
          // 提示先于任何 await 弹出（2026-11-23 P1）：此前先等版本刷新再提示，
          // 刷新期间用户切到别的成果时，归属检查会把"已保存"提示吞掉
          this.$message.warning(`已保存为 V${saved.current_revision_no}；保存期间又有新的修改，请再次保存。`);
          // 保存事务已成功：先解除 saving（工具栏立即可用），再发不阻塞的版本刷新
          // ——版本接口慢时按钮不再被占到刷新结束
          this.saving = false;
          this.refreshReviewAfterSave(stillOwnsState);
          this.loadRevisions().catch(() => {
            if (!stillOwnsState()) return;
            this.$message.warning(`已保存为 V${saved.current_revision_no}；版本列表刷新失败，可手动刷新查看。`);
          });
          return;
        }
        // 画布换成服务端规范化后的新版本：全部面都是后端校验过的，逐面的校验状态清空；
        // 在途的校验响应回来时指纹对不上，自然判为过期
        this.validationScheduler.cancel();
        this.validationCoordinator.reset();
        this.simplifiedResults.clear();
        this.draw.set(saved.feature_collection || emptyFeatureCollection());
        // 新版本即新基线：编辑历史作废，撤销只服务当前版本的未保存手势
        this.resetEditHistory();
        this.setSelectedDrawIds([]);
        // 问题11（2026-11-15，自 B2 候选移植 2026-11-23）：保存成功与列表刷新
        // 分离——刷新失败不伪装成保存失败，不诱导用户重复保存
        this.$message.success(`已保存为 V${saved.current_revision_no}`);
        // 同上：先解除 saving，再发不阻塞的版本刷新
        this.saving = false;
        this.refreshReviewAfterSave(stillOwnsState);
        this.loadRevisions().catch(() => {
          if (!stillOwnsState()) return;
          this.$message.warning(`已保存为 V${saved.current_revision_no}；版本列表刷新失败，可手动刷新查看。`);
        });
      } catch (error) {
        if (!stillOwnsState()) return;
        if (error?.status === 409) {
          this.$message.error('该成果已有新版本，请重新加载后再编辑；系统不会自动覆盖他人的修改。');
        } else if (error?.details?.code === 'TOPOLOGY_CHECK_INCOMPLETE') {
          this.$message.error(`几何检查未完成：${this.topologyFailureMessage(error)}`);
        } else if (error?.status === 422) {
          this.locateSaveValidationFailure(error, submittedDrawIds);
        } else if (!saveStarted && (error?.kind === 'timeout' || error?.kind === 'network')) {
          this.$message.error('几何检查连接失败，尚未提交保存；画布修改仍保留，请检查网络后重试。');
        } else if (error?.kind === 'timeout') {
          // 超时不等于没保存：服务端可能已经写入了新版本。直接重试会撞上「已有新版本」，
          // 所以先让用户查看正式版本并保留画布中的修改
          this.$message.error('保存请求超时，暂不能确定是否已保存。可先导出草稿，再点「重新加载」查看是否已生成新版本。');
        } else if (error?.kind === 'network') {
          this.$message.error('网络连接中断，修改仍保留在画布中。请检查网络后重新点击「保存新版本」。');
        } else {
          this.$message.error(error?.message || '保存分类成果失败');
        }
      } finally {
        // 上下文已被更新的 reload 接管时 saving 由该 reload 复位，这里不动
        if (stillOwnsState() || this.reloadSeq === -1) {
          this.saving = false;
        }
      }
    },
    applyFeatureIdMap(idMap) {
      // 竞态分支：把服务端分配的正式 manual-* ID 写回画布要素的
      // properties.feature_id（业务 ID，与 MapboxDraw 内部要素 id 无关）。
      // setFeatureProperty 为编程式 API（suppressAPIEvents 默认 true），
      // 不触发 draw.update，不会造成额外手势记录
      if (!this.draw || !idMap.size) return;
      this.draw.getAll().features.forEach((feature) => {
        const current = feature.properties?.feature_id;
        if (typeof current === 'string' && idMap.has(current)) {
          this.draw.setFeatureProperty(feature.id, 'feature_id', idMap.get(current));
        }
      });
    },
    async loadRevisions() {
      if (!this.context) return false;
      // 响应归属检查（问题12，2026-11-15 移植；2026-11-23 P1 补全为四项）：以
      // reloadSeq 为编辑会话代次，发出前捕获会话代次、请求序号、项目与成果；返回后
      // 四项全部一致才写 revisions 并返回 true，否则返回 false 且不动任何状态。
      // 此前只比后三项：同一成果"重新加载"后，本方法自己发的请求没登记进会话，
      // 更早发出的旧 loadRevisions 响应归属检查全部通过——版本列表先显示 V2
      // 又被旧响应改回 V1
      const { projectId, resultId } = this.context;
      const sessionSeq = this.reloadSeq;
      const seq = (this.revisionsLoadSeq = (this.revisionsLoadSeq || 0) + 1);
      this.revisionsLoading = true;
      let payload;
      try {
        payload = await getClassificationRevisions(projectId, resultId);
      } finally {
        // 只有仍是当前会话的最新请求才收起 loading：过期请求的 finally 不得
        // 提前收起新请求的"加载中"
        if (seq === this.revisionsLoadSeq && sessionSeq === this.reloadSeq) {
          this.revisionsLoading = false;
        }
      }
      const current = this.context;
      if (
        sessionSeq !== this.reloadSeq
        || seq !== this.revisionsLoadSeq
        || !current
        || current.projectId !== projectId
        || current.resultId !== resultId
      ) {
        return false;
      }
      this.revisions = payload?.revisions || [];
      if (this.compareFrom == null && this.revisions.length) this.compareFrom = this.revisions[0].revision_no;
      if (this.compareTo == null && this.revisions.length) this.compareTo = this.result.current_revision_no;
      return true;
    },
    revisionChangeLabel(row) {
      return [row.added && '新增', row.removed && '删除', row.class_changed && '改类', row.geometry_changed && '几何变化'].filter(Boolean).join('、');
    },
    // 回滚到选中的历史版本（第二批）：先只读预览差异与几何影响，用户确认后由服务端重新校验并以新修订落库，
    // 历史版本不变。画布有未保存修改时不进入——回滚会拿历史内容整幅替换画布，未保存的编辑不能被静默丢掉。
    // 与保存腿同构的上下文守卫（reloadSeq / 项目 / 成果）加画布比对：预览、确认期间换了成果或画布变了就不继续
    async rollbackToSelected() {
      if (!this.context || !this.result || !this.draw || this.saving || this.rollbackPending) return;
      if (this.isDirty || this.isSketching() || this.compareTo == null) return;
      const seq = this.reloadSeq;
      const {projectId,resultId} = this.context;
      const target = this.compareTo, base = this.result.current_revision_no;
      if (target === base) return;  // 目标就是当前版本，没有可恢复的内容；服务端同样拒绝
      const snapshot = this.currentDrawJson(), editSeq = this.editGeneration;
      const owns = () => this.reloadSeq === seq && this.context?.projectId === projectId && this.context?.resultId === resultId;
      const unchanged = () => this.result?.current_revision_no === base && this.compareTo === target && this.editGeneration === editSeq && this.currentDrawJson() === snapshot && !this.isSketching();
      let sent = false;
      this.saving = true;
      try {
        const preview = await previewClassificationRollback(projectId,resultId,{base_revision_no:base,target_revision_no:target});
        if (!owns()) return;
        if (!unchanged()) { this.$message.warning('预览期间画布已改变，请先处理编辑再回滚。'); return; }
        const meta = preview.target_revision || {};
        const message = rollbackConfirmMessage(
          preview, target, base + 1, this.formatTopologyArea,
          [meta.author, meta.author && this.formatTime(meta.created_at)].filter(Boolean).join(' · '),
        );
        const confirmed = await this.$confirm(message, '确认回滚', {confirmButtonText:'确认回滚',cancelButtonText:'取消',type:'warning',closeOnClickModal:false})
          .then(() => true, () => false);
        if (!confirmed || !owns()) return;  // 取消：画布与正式版本都不动
        if (!unchanged()) { this.$message.warning('确认期间画布已改变，本次没有回滚。'); return; }
        // 提交期间会用历史内容整幅替换画布：冻结地图，不让这个期间的编辑与结果冲突
        if (typeof document !== 'undefined' && this.$refs?.mapContainer?.contains?.(document.activeElement)) document.activeElement.blur();
        sent = true;
        this.rollbackPending = true;
        const saved = await rollbackClassificationRevision(projectId,resultId,{
          base_revision_no:base,target_revision_no:target,confirm:true,fingerprint:preview.fingerprint,
        });
        if (!owns()) return;
        if (!unchanged()) {
          // 地图冻结期间仍有画布变化（键盘或其他脚本）：服务端已回滚，本地画布与它的草稿基准原样保留并提示留存
          this.$message.warning(`已回滚为新版本 V${saved.current_revision_no}；但请求期间画布又有修改，请先导出草稿再重新加载。`);
          return;
        }
        this.result.current_feature_collection = saved.feature_collection;
        this.result.current_revision_no = saved.current_revision_no;
        // 以下与保存成功后画布未被改动的分支相同：画布换成服务端规范化后的正式版本，新版本即编辑基线
        this.validationScheduler.cancel();
        this.validationCoordinator.reset();
        this.simplifiedResults.clear();
        this.draw.set(saved.feature_collection || emptyFeatureCollection());
        this.resetEditHistory();
        this.setSelectedDrawIds([]);
        this.comparison = null;
        this.$message.success(`已回滚为新版本 V${saved.current_revision_no}，历史版本保持不变`);
        this.saving = false;
        this.refreshReviewAfterSave(owns);
        this.loadRevisions().catch(() => {
          if (owns()) this.$message.warning(`已回滚为新版本 V${saved.current_revision_no}；版本列表刷新失败，可点击「重新加载」查看。`);
        });
      } catch (error) {
        if (!owns()) return;
        if (sent && (error?.kind === 'timeout' || error?.kind === 'network')) {
          this.$message.error('回滚请求没有收到结果，暂不能确定是否已生成新版本。请先导出草稿，再点「重新加载」查看正式版本。');
        } else {
          this.$message.error(rollbackFailureMessage(error, '回滚预览或保存失败。', this.topologyFailureMessage(error)));
        }
      } finally {
        if (owns() || this.reloadSeq === -1) {
          this.saving = false;
          this.rollbackPending = false;
        }
      }
    },
    async compareRevisions() {
      if (!this.context || this.comparing || this.isSketching() || this.compareFrom == null || this.compareTo == null) return;
      const seq = this.reloadSeq;
      const {projectId,resultId} = this.context;
      const from = this.compareFrom, to = this.compareTo;
      const owns = () => this.reloadSeq === seq && this.context?.projectId === projectId && this.context?.resultId === resultId;
      this.comparing = true;
      try {
        const comparison = await compareClassificationRevisions(projectId,resultId,from,to);
        if (!owns() || this.compareFrom !== from || this.compareTo !== to) return;
        if (!comparison?.from_revision || !comparison?.to_revision || !Array.isArray(comparison?.changes)) throw new Error('版本对比结果不完整');
        this.comparison = comparison;
        this.comparisonPage = 0;
      } catch (error) {
        if (owns() && this.compareFrom === from && this.compareTo === to) this.$message.error(requestFailureReason(error, '版本对比失败，请重试。'));
      } finally {
        if (owns()) this.comparing = false;
      }
    },
    locateRevisionDifference(row) {
      if (!this.map || !this.draw || this.isSketching() || !this.comparison) return;
      const bounds = row.after_bounds || row.before_bounds;
      let selected = false;
      if (this.comparison.to_revision.revision_no === this.result.current_revision_no && !this.isDirty) {
        const feature = this.draw.getAll().features.find((item) => item.properties?.feature_id === row.feature_id);
        if (feature) {
          this.changeDrawMode('simple_select', {featureIds:[feature.id]});
          this.setSelectedDrawIds([feature.id]);
          selected = true;
        }
      }
      if (bounds) this.map.fitBounds([[bounds[0],bounds[1]],[bounds[2],bounds[3]]], {padding:60,maxZoom:21,duration:350});
      if (!selected) this.$message.info('已定位差异范围；历史几何未显示，现有选中图斑不代表该差异。');
    },
    // 保存 422 定位（E2-d，2026-11-23）：后端 details 带 feature_index（提交 FC 的
    // 0 起下标，与 draw.getAll().features 同序）与 reason。此前只回显"无法保存：
    // 原因"，用户找不到是哪个面；现在在地图上选中并定位到出错的要素。
    // 不带 feature_index 的请求体级错误、下标非法、或该面在保存期间已被删除时，
    // 退化为只回显原因 / 序号。
    locateSaveValidationFailure(error, submittedDrawIds) {
      const reason = error?.details?.reason || error?.details?.message || error?.message;
      const featureIndex = error?.details?.feature_index;
      const total = submittedDrawIds.length;
      if (!Number.isInteger(featureIndex) || featureIndex < 0 || featureIndex >= total) {
        this.$message.error(`无法保存：${reason}`);
        return;
      }
      const targetId = submittedDrawIds[featureIndex];
      let target = null;
      try {
        target = this.draw?.get(targetId) || null;
      } catch (_) {
        // 保存期间该面已被删除：无法定位
        target = null;
      }
      // 保存期间用户可能又开始画面：此时切换模式会把草稿结束或丢弃，只提示、不定位
      const sketching = this.isSketching();
      if (target && !sketching) {
        this.draw.changeMode('simple_select', { featureIds: [targetId] });
        this.drawMode = this.draw.getMode();
        // 已处于 simple_select 时 changeMode 静默改选、不发 selectionchange，同步本地选中态
        this.setSelectedDrawIds([targetId]);
        const bounds = resolveFocusBounds({ type: 'FeatureCollection', features: [target] }, null, null);
        if (bounds && this.map) {
          this.map.fitBounds(
            [[bounds[0], bounds[1]], [bounds[2], bounds[3]]],
            { padding: 80, maxZoom: 18, duration: 400 },
          );
        }
      }
      const located = target && !sketching ? '，已在地图上选中并定位' : '';
      this.$message.error(`无法保存：第 ${featureIndex + 1} 个面（共 ${total} 个）${reason}${located}`);
    },
    async downloadCurrent() {
      if (!this.context) return;
      // 导出腿上下文守卫（与保存腿同构，2026-11-23 P1）：导出 A 期间切到成果 B，
      // A 的错误提示与 exporting 复位不得落到 B
      const seq = this.reloadSeq;
      const exportResultId = this.context.resultId;
      const stillOwnsState = () => this.reloadSeq === seq && this.context?.resultId === exportResultId;
      if (this.isDirty) {
        this.exportDraft(exportResultId);
        return;
      }
      this.exporting = true;
      try {
        const response = await exportClassificationResult(this.context.projectId, exportResultId);
        saveBlobAsFile(
          response.data,
          filenameFromContentDisposition(response.headers?.['content-disposition']),
        );
      } catch (error) {
        if (!stillOwnsState()) return;
        this.$message.error(error?.message || '导出当前分类成果失败');
      } finally {
        // 上下文已被更新的 reload 接管时 exporting 由该 reload 复位，这里不动
        if (stillOwnsState() || this.reloadSeq === -1) {
          this.exporting = false;
        }
      }
    },
    // 草稿导出（E2-e，2026-11-23）：服务端接口导出的是已保存版本，有未保存修改时
    // 导出的不是用户看到的内容。改为在客户端导出当前画布（与保存提交同一套规范化：
    // 只保留 class_code / feature_id），文件名标明"基于 Vn 的未保存草稿"
    exportDraft(resultId) {
      if (this.isSketching()) {
        this.warnSketchInProgress();
        return;
      }
      let draft;
      try {
        draft = buildEditableFeatureCollection(this.draw.getAll());
      } catch (error) {
        this.$message.error(error?.message || '草稿矢量数据无效');
        return;
      }
      saveBlobAsFile(
        new Blob([JSON.stringify(draft)], { type: 'application/geo+json' }),
        draftExportFilename(resultId, this.result?.current_revision_no),
      );
      this.$message.info('已导出草稿（包含未保存的修改）；保存后导出的才是正式版本');
    },
    classColor(definition) {
      return resolveClassColor(definition);
    },
    formatTime(value) {
      if (!value) return '时间未知';
      const date = new Date(value);
      return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', { hour12: false });
    },
    async goBack() {
      if (this.minerReturnUrl) {
        if (!(await this.confirmDiscardUnsaved())) return;
        if (!(await this.flushLocalDraft())) return;
        window.location.assign(this.minerReturnUrl);
        return;
      }
      const query = this.context ? { project_id: String(this.context.projectId) } : {};
      this.$router.push({ path: '/segmentation', query });
    },
  },
};
</script>

<style scoped>
/* mapbox-gl-draw 控件沿用旧 mapboxgl-ctrl 前缀类；maplibre-gl.css 只对自身
   .maplibregl-ctrl 恢复 pointer-events:auto（角容器默认 none），旧前缀组不被
   匹配 → 绘制/删除按钮可见但真实点击不可命中（H-3 真实栈发现）。此处补桥。 */
.editor-workspace :deep(.mapboxgl-ctrl-group) {
  pointer-events: auto;
}

/* 2026-12-01 使用人视角审视：画布原先固定 650px 高、上方堆了约 430px（标题/提示/工具栏），
   1366×768 的笔记本首屏只看得到 472px，做顶点编辑太挤。改为编辑页撑满主区域
   （外壳 100dvh，减去外壳内边距与顶栏共 98px），画布吃掉剩余高度，
   两侧面板内部滚动、可收起；容器尺寸变化由 ResizeObserver 通知地图重排 */
.classification-editor {
  display: flex;
  flex-direction: column;
  /* 高度在运行时按编辑页在滚动容器里的真实位置计算（fitEditorHeight），不写固定扣除值；
     含内边距（border-box），否则上下内边距会让主区域多出十几像素的滚动 */
  box-sizing: border-box;
  padding: 10px 0 12px;
  color: var(--text-primary);
}

.editor-header,
.editor-toolbar,
.editor-workspace,
.editor-alert {
  /* 纵向弹性布局里，交叉轴上的 auto 外边距会取消撑满，需显式给宽度 */
  width: 100%;
  margin-right: auto;
  margin-left: auto;
}

.editor-header,
.editor-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
}

.editor-header {
  flex: none;
  margin-bottom: 10px;
}

.eyebrow {
  margin: 0 0 2px;
  color: var(--primary-color);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.12em;
}

h1 {
  margin: 0;
  font-size: clamp(20px, 2.2vw, 26px);
  line-height: 1.18;
}

.subtitle {
  margin: 4px 0 0;
  color: var(--text-secondary);
}

.editor-title {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 14px;
}

.editor-title .subtitle {
  margin: 0;
}

.header-actions,
.toolbar-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  justify-content: flex-end;
}

.editor-alert {
  flex: none;
  margin-top: 10px;
}

.source-imagery-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
  margin: 8px auto 0;
  color: #4d6460;
  font-size: 12px;
}
.source-imagery-bar[data-available="false"] { color: #a86a1b; }
/* 影像只盖住矿区一部分：同样用醒目色，提醒其余区域只有项目底图 */
.source-imagery-bar[data-coverage="partial"] { color: #a86a1b; }
.source-imagery-text { overflow-wrap: anywhere; }

.editor-toolbar {
  flex: none;
  margin-top: 10px;
  margin-bottom: 10px;
  min-height: 56px;
  padding: 0 16px;
  border: 1px solid var(--border-color);
  border-radius: 14px;
  background: var(--bg-card);
  box-shadow: var(--shadow-sm);
}

.toolbar-state {
  display: flex;
  align-items: center;
  gap: 9px;
  color: var(--text-secondary);
  font-size: 14px;
}

.state-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--success-color);
}

.state-dot.dirty {
  background: #f59e0b;
}

.selection-count {
  padding-left: 9px;
  border-left: 1px solid var(--border-color);
  color: var(--text-muted);
}

/* 编辑期校验的状态：校验中（灰）/ 未通过（红）/ 未确认（橙，悬停有说明） */
.validation-state {
  margin-left: 10px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 12px;
  cursor: help;
}

.validation-state.is-pending {
  background: #eef1f5;
  color: var(--text-muted);
}

.validation-state.is-invalid {
  background: #fdecea;
  color: #c0392b;
}

.validation-state.is-unknown {
  background: #fdf3e7;
  color: #b45309;
}

.editor-workspace {
  display: grid;
  /* 列宽（含侧栏收起后的列宽）由全局主题 liquid-glass.css 的 #app 级规则定义，这里不重复 */
  /* 行高由容器决定而不是最高的那个面板（版本记录多时会把行撑开、页面溢出），面板内部滚动 */
  grid-template-rows: minmax(0, 1fr);
  gap: 12px;
  flex: 1;
  /* 矮屏幕（如 1366×768）上宁可页面略有滚动，也保证画布不低于这个高度 */
  min-height: 460px;
}

.editor-panel,
.map-card {
  overflow: hidden;
  border: 1px solid var(--border-color);
  border-radius: 14px;
  background: var(--bg-card);
  box-shadow: var(--shadow-sm);
}

.editor-panel {
  min-height: 0;
  padding: 15px;
  overflow: auto;
}

.panel-strip {
  border: 1px solid var(--border-color);
  border-radius: 14px;
  background: var(--bg-card);
  color: var(--text-secondary);
  font-size: 12px;
  writing-mode: vertical-rl;
  cursor: pointer;
}

.panel-strip:hover { color: var(--primary-color); border-color: var(--primary-color); }

.panel-toggle {
  align-self: flex-end;
  margin-top: -2px;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--text-muted);
  font-size: 12px;
  cursor: pointer;
}

.panel-toggle:hover { color: var(--primary-color); }

.feature-selection, .feature-list, .fill-control, .review-strip {
  display: block;
  margin-top: 12px;
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.5;
}
.review-strip { padding: 8px; border: 1px solid rgba(245, 158, 11, 0.45); border-radius: 6px; background: rgba(245, 158, 11, 0.08); }
.review-strip > span { margin-left: 8px; }
.review-strip small { display: block; color: var(--text-muted); }
.feature-selection strong, .feature-row span { overflow-wrap: anywhere; }
.feature-list summary { cursor: pointer; font-weight: 700; }
.topology-report[open] { max-height: 240px; overflow-y: auto; }
.revision-compare { max-height: 380px; overflow-y: auto; font-size: 12px; line-height: 1.5; }
.revision-compare label { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin: 6px 0; }
.revision-compare select { min-width: 75px; }
.revision-compare small { display: block; overflow-wrap: anywhere; }
/* 回滚按钮下方的原因说明：紧贴按钮下沿不好认（1366 宽实测），留出一行间距 */
.revision-compare .rollback-hint { margin-top: 4px; }
.feature-list > input, .feature-list > select { box-sizing: border-box; width: 100%; margin-top: 6px; }
.feature-navigation { display: flex; gap: 6px; margin: 7px 0; }
.feature-navigation button { flex: 1; }
.feature-row { display: block; width: 100%; padding: 6px; text-align: left; border: 1px solid transparent; background: transparent; cursor: pointer; }
.feature-row.active { border-color: var(--primary-color); background: var(--bg-secondary); }
.feature-row small { display: block; color: var(--text-muted); }
.fill-control input[type="range"] { width: 90px; vertical-align: middle; }

.panel-heading {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-bottom: 13px;
  border-bottom: 1px solid var(--border-light);
}

.panel-heading span {
  font-weight: 700;
}

.panel-heading small,
.panel-note,
.revision-list small {
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.55;
}

.class-option {
  display: grid;
  grid-template-columns: 14px 1fr;
  align-items: center;
  width: 100%;
  margin-top: 9px;
  padding: 9px 8px;
  border: 1px solid transparent;
  border-radius: 9px;
  background: transparent;
  color: var(--text-primary);
  cursor: pointer;
  text-align: left;
}

.class-option:hover:not(:disabled),
.class-option.active {
  border-color: rgba(43, 182, 173, 0.38);
  background: var(--primary-hover);
}

.class-option:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.class-option small {
  grid-column: 2;
  margin-top: 2px;
  color: var(--text-muted);
}

.class-swatch {
  width: 11px;
  height: 11px;
  border: 1px solid rgba(31, 45, 61, 0.28);
  border-radius: 50%;
}

.panel-note {
  margin-top: 17px;
  padding-top: 14px;
  border-top: 1px solid var(--border-light);
}

/* 键盘操作说明（2026-11-24）：默认收起，只占一行；展开后用版本记录下方的空白 */
.key-hints {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--border-light);
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.7;
}

.key-hints summary {
  color: var(--text-secondary);
  font-weight: 600;
  cursor: pointer;
}

.key-hints ul {
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
}

.key-hints li + li {
  margin-top: 4px;
}

.key-hints kbd {
  display: inline-block;
  padding: 0 5px;
  border: 1px solid var(--border-color);
  border-radius: 4px;
  background: var(--bg-card);
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 11px;
  line-height: 18px;
}

.map-card {
  position: relative;
  height: 100%;
  min-height: 0;
}

.classification-map {
  width: 100%;
  height: 100%;
  min-height: 320px;
}
.split-drawing-overlay { position: absolute; inset: 0; z-index: 4; cursor: crosshair; }
.split-drawing-overlay.preview { cursor: default; }

/* 回滚提交在途（2026-12-05）：这一步会用历史内容整幅替换画布，期间的鼠标编辑没法并入结果。
   请求返回前冻结地图；撤销 / 重做 / 保存 / 改类已由 saving 拦下 */
.map-card.rollback-pending .classification-map,
.map-card.rollback-pending .classification-map * { pointer-events: none; }
.map-freeze-note {
  position: absolute;
  left: 50%;
  top: 12px;
  transform: translateX(-50%);
  z-index: 5;
  padding: 6px 12px;
  border-radius: 999px;
  background: rgba(17, 24, 39, 0.78);
  color: #fff;
  font-size: 12px;
  pointer-events: none;
}

/* 纯文字提示，没有可点内容：不拦截鼠标。否则被它盖住的那块地图上点击画不出顶点、
   选不中图斑，且没有任何反馈（2026-11-24 真实浏览器回归抓到；没有底图的项目一直显示它） */
.map-notice {
  position: absolute;
  pointer-events: none;
  right: 14px;
  bottom: 14px;
  max-width: 330px;
  padding: 10px 12px;
  border: 1px solid rgba(217, 119, 6, 0.24);
  border-radius: 9px;
  background: rgba(255, 251, 235, 0.94);
  color: #92400e;
  font-size: 12px;
  line-height: 1.55;
}

/* 版本列表加载中占位（2026-11-23 P1）：与版本条目的次要文字同一视觉层级 */
.revision-loading {
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.55;
}

.revision-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.revision-list li {
  padding: 13px 0;
  border-bottom: 1px solid var(--border-light);
}

.revision-list li:last-child {
  border-bottom: 0;
}

.revision-list div {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.revision-list span {
  color: var(--text-secondary);
  font-size: 12px;
}

@media (max-width: 1120px) {
  .editor-workspace {
    grid-template-columns: 200px minmax(420px, 1fr);
  }

  .revision-panel {
    grid-column: 1 / -1;
  }

  .revision-list {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 0 16px;
  }
}

@media (max-width: 760px) {
  .classification-editor {
    padding-top: 14px;
  }

  .editor-header,
  .editor-toolbar {
    align-items: flex-start;
    flex-direction: column;
  }

  .toolbar-actions {
    justify-content: flex-start;
  }

  .editor-workspace {
    grid-template-columns: 1fr;
    min-height: auto;
  }

  .class-panel {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0 8px;
  }

  .class-panel .panel-heading,
  .class-panel .panel-note {
    grid-column: 1 - / -1;
  }

  .map-card,
  .classification-map {
    min-height: 500px;
  }
}
</style>
