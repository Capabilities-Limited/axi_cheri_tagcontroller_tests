`include "axi/typedef.svh"
`include "axi/assign.svh"
`include "register_interface/typedef.svh"
`include "register_interface/assign.svh"

module tag_ctrl_testharness #(
    parameter int unsigned AXI_ADDR_WIDTH = 64,
    parameter int unsigned AXI_DATA_WIDTH = 64,
    parameter int unsigned AXI_ID_WIDTH = 6,
    parameter int unsigned AXI_USER_WIDTH = 1,
    parameter int unsigned AXI_STRB_WIDTH = AXI_DATA_WIDTH / 8,
    // DUT behaviour flags, passed to axi_tagctrl_top. `run.py --set NAME=VALUE` overrides them
    // (scripts/ci.sh turns TAGCTRL_<NAME> variables into --set).
    parameter logic INIT_START = 1'b1,
    parameter logic INIT_LOCKED = 1'b0,
    parameter logic ALLOW_RESUME = 1'b0,
    parameter logic ALLOW_FLUSH_WHEN_LOCKED = 1'b0,
    // Tag bits per root and leaf flit, one per capability.
    parameter int unsigned ROOT_FLIT_BITS = 4,
    parameter int unsigned LEAF_FLIT_BITS = 4,
    // Capabilities per root bit, and so per leaf line. 256 caps cover 4 KiB, so no AXI request
    // spans two root bits; fewer let one request span two.
    parameter int unsigned GROUPING_FACTOR = 256
) (
    input  logic clk_i,
    input  logic rst_ni,

    input  logic [AXI_ID_WIDTH-1:0] cfg_aw_id,
    input  logic [AXI_ADDR_WIDTH-1:0] cfg_aw_addr,
    input  axi_pkg::len_t cfg_aw_len,
    input  axi_pkg::size_t cfg_aw_size,
    input  axi_pkg::burst_t cfg_aw_burst,
    input  logic [AXI_USER_WIDTH-1:0] cfg_aw_user,
    input  logic cfg_aw_valid,
    output logic cfg_aw_ready,

    input  logic [AXI_DATA_WIDTH-1:0] cfg_w_data,
    input  logic [AXI_STRB_WIDTH-1:0] cfg_w_strb,
    input  logic cfg_w_last,
    input  logic [AXI_USER_WIDTH-1:0] cfg_w_user,
    input  logic cfg_w_valid,
    output logic cfg_w_ready,

    output logic [AXI_ID_WIDTH-1:0] cfg_b_id,
    output axi_pkg::resp_t cfg_b_resp,
    output logic [AXI_USER_WIDTH-1:0] cfg_b_user,
    output logic cfg_b_valid,
    input  logic cfg_b_ready,

    input  logic [AXI_ID_WIDTH-1:0] cfg_ar_id,
    input  logic [AXI_ADDR_WIDTH-1:0] cfg_ar_addr,
    input  axi_pkg::len_t cfg_ar_len,
    input  axi_pkg::size_t cfg_ar_size,
    input  axi_pkg::burst_t cfg_ar_burst,
    input  logic [AXI_USER_WIDTH-1:0] cfg_ar_user,
    input  logic cfg_ar_valid,
    output logic cfg_ar_ready,

    output logic [AXI_ID_WIDTH-1:0] cfg_r_id,
    output logic [AXI_DATA_WIDTH-1:0] cfg_r_data,
    output axi_pkg::resp_t cfg_r_resp,
    output logic cfg_r_last,
    output logic [AXI_USER_WIDTH-1:0] cfg_r_user,
    output logic cfg_r_valid,
    input  logic cfg_r_ready,

    input  logic [AXI_ID_WIDTH-1:0] cpu_aw_id,
    input  logic [AXI_ADDR_WIDTH-1:0] cpu_aw_addr,
    input  axi_pkg::len_t cpu_aw_len,
    input  axi_pkg::size_t cpu_aw_size,
    input  axi_pkg::burst_t cpu_aw_burst,
    input  logic [AXI_USER_WIDTH-1:0] cpu_aw_user,
    input  logic cpu_aw_valid,
    output logic cpu_aw_ready,

    input  logic [AXI_DATA_WIDTH-1:0] cpu_w_data,
    input  logic [AXI_STRB_WIDTH-1:0] cpu_w_strb,
    input  logic cpu_w_last,
    input  logic [AXI_USER_WIDTH-1:0] cpu_w_user,
    input  logic cpu_w_valid,
    output logic cpu_w_ready,

    output logic [AXI_ID_WIDTH-1:0] cpu_b_id,
    output axi_pkg::resp_t cpu_b_resp,
    output logic [AXI_USER_WIDTH-1:0] cpu_b_user,
    output logic cpu_b_valid,
    input  logic cpu_b_ready,

    input  logic [AXI_ID_WIDTH-1:0] cpu_ar_id,
    input  logic [AXI_ADDR_WIDTH-1:0] cpu_ar_addr,
    input  axi_pkg::len_t cpu_ar_len,
    input  axi_pkg::size_t cpu_ar_size,
    input  axi_pkg::burst_t cpu_ar_burst,
    input  logic [AXI_USER_WIDTH-1:0] cpu_ar_user,
    input  logic cpu_ar_valid,
    output logic cpu_ar_ready,

    output logic [AXI_ID_WIDTH-1:0] cpu_r_id,
    output logic [AXI_DATA_WIDTH-1:0] cpu_r_data,
    output axi_pkg::resp_t cpu_r_resp,
    output logic cpu_r_last,
    output logic [AXI_USER_WIDTH-1:0] cpu_r_user,
    output logic cpu_r_valid,
    input  logic cpu_r_ready,

    // Memory-side AXI bus: the controller is the manager, the testbench memory the subordinate.
    // Its IDs are one bit wider than the cpu port's.
    output logic [AXI_ID_WIDTH:0] mem_aw_id,
    output logic [AXI_ADDR_WIDTH-1:0] mem_aw_addr,
    output axi_pkg::len_t mem_aw_len,
    output axi_pkg::size_t mem_aw_size,
    output axi_pkg::burst_t mem_aw_burst,
    output logic [AXI_USER_WIDTH-1:0] mem_aw_user,
    output logic mem_aw_valid,
    input  logic mem_aw_ready,

    output logic [AXI_DATA_WIDTH-1:0] mem_w_data,
    output logic [AXI_STRB_WIDTH-1:0] mem_w_strb,
    output logic mem_w_last,
    output logic [AXI_USER_WIDTH-1:0] mem_w_user,
    output logic mem_w_valid,
    input  logic mem_w_ready,

    input  logic [AXI_ID_WIDTH:0] mem_b_id,
    input  axi_pkg::resp_t mem_b_resp,
    input  logic [AXI_USER_WIDTH-1:0] mem_b_user,
    input  logic mem_b_valid,
    output logic mem_b_ready,

    output logic [AXI_ID_WIDTH:0] mem_ar_id,
    output logic [AXI_ADDR_WIDTH-1:0] mem_ar_addr,
    output axi_pkg::len_t mem_ar_len,
    output axi_pkg::size_t mem_ar_size,
    output axi_pkg::burst_t mem_ar_burst,
    output logic [AXI_USER_WIDTH-1:0] mem_ar_user,
    output logic mem_ar_valid,
    input  logic mem_ar_ready,

    input  logic [AXI_ID_WIDTH:0] mem_r_id,
    input  logic [AXI_DATA_WIDTH-1:0] mem_r_data,
    input  axi_pkg::resp_t mem_r_resp,
    input  logic mem_r_last,
    input  logic [AXI_USER_WIDTH-1:0] mem_r_user,
    input  logic mem_r_valid,
    output logic mem_r_ready
);
  // Public so the testbench can read them (test/tb/bench.py, test/tb/scenarios.py).
  /*verilator public_on*/
  localparam int unsigned CapSize = 128;
  localparam int unsigned PerfCounters = 8;
  localparam int unsigned DRAMMemBase = 64'h8000_0000;
  localparam int unsigned DRAMMemLength = 64'h0080_0000;
  localparam int unsigned TagCacheMemBase = 64'h9000_0000;
  localparam int unsigned AxiIdWidth = AXI_ID_WIDTH;
  localparam int unsigned AxiAddrWidth = AXI_ADDR_WIDTH;
  localparam int unsigned AxiDataWidth = AXI_DATA_WIDTH;
  localparam int unsigned AxiUserWidth = AXI_USER_WIDTH;
  localparam logic InitStart = INIT_START;
  localparam logic InitLocked = INIT_LOCKED;
  localparam logic AllowResume = ALLOW_RESUME;
  localparam int unsigned LeafFlitBits = LEAF_FLIT_BITS;
  localparam int unsigned GroupingFactor = GROUPING_FACTOR;
  localparam logic AllowFlushWhenLocked = ALLOW_FLUSH_WHEN_LOCKED;
  /*verilator public_off*/

  localparam int unsigned AxiStrbWidth = AxiDataWidth / 8;
  typedef logic [AxiIdWidth-1:0] axi_slv_id_t;
  typedef logic [AxiIdWidth:0] axi_mst_id_t;
  typedef logic [AxiAddrWidth-1:0] axi_addr_t;
  typedef logic [AxiDataWidth-1:0] axi_data_t;
  typedef logic [AxiStrbWidth-1:0] axi_strb_t;
  typedef logic [AxiUserWidth-1:0] axi_user_t;

  `AXI_TYPEDEF_AW_CHAN_T(axi_slv_aw_t, axi_addr_t, axi_slv_id_t, axi_user_t)
  `AXI_TYPEDEF_AW_CHAN_T(axi_mst_aw_t, axi_addr_t, axi_mst_id_t, axi_user_t)
  `AXI_TYPEDEF_W_CHAN_T(axi_w_t, axi_data_t, axi_strb_t, axi_user_t)
  `AXI_TYPEDEF_B_CHAN_T(axi_slv_b_t, axi_slv_id_t, axi_user_t)
  `AXI_TYPEDEF_B_CHAN_T(axi_mst_b_t, axi_mst_id_t, axi_user_t)
  `AXI_TYPEDEF_AR_CHAN_T(axi_slv_ar_t, axi_addr_t, axi_slv_id_t, axi_user_t)
  `AXI_TYPEDEF_AR_CHAN_T(axi_mst_ar_t, axi_addr_t, axi_mst_id_t, axi_user_t)
  `AXI_TYPEDEF_R_CHAN_T(axi_slv_r_t, axi_data_t, axi_slv_id_t, axi_user_t)
  `AXI_TYPEDEF_R_CHAN_T(axi_mst_r_t, axi_data_t, axi_mst_id_t, axi_user_t)

  `AXI_TYPEDEF_REQ_T(axi_slv_req_t, axi_slv_aw_t, axi_w_t, axi_slv_ar_t)
  `AXI_TYPEDEF_RESP_T(axi_slv_resp_t, axi_slv_b_t, axi_slv_r_t)
  `AXI_TYPEDEF_REQ_T(axi_mst_req_t, axi_mst_aw_t, axi_w_t, axi_mst_ar_t)
  `AXI_TYPEDEF_RESP_T(axi_mst_resp_t, axi_mst_b_t, axi_mst_r_t)

  `REG_BUS_TYPEDEF_ALL(conf, logic [31:0], logic [31:0], logic [3:0])

  axi_slv_req_t axi_cpu_req;
  axi_slv_resp_t axi_cpu_resp;
  axi_slv_req_t axi_cfg_req;
  axi_slv_resp_t axi_cfg_resp;
  axi_mst_req_t axi_mem_req;
  axi_mst_resp_t axi_mem_resp;

  AXI_BUS #(
      .AXI_ADDR_WIDTH(AxiAddrWidth),
      .AXI_DATA_WIDTH(AxiDataWidth),
      .AXI_ID_WIDTH(AxiIdWidth),
      .AXI_USER_WIDTH(AxiUserWidth)
  ) axi_cpu ();

  AXI_BUS #(
      .AXI_ADDR_WIDTH(AxiAddrWidth),
      .AXI_DATA_WIDTH(AxiDataWidth),
      .AXI_ID_WIDTH(AxiIdWidth),
      .AXI_USER_WIDTH(AxiUserWidth)
  ) axi_cfg ();

  `AXI_ASSIGN_TO_REQ(axi_cpu_req, axi_cpu)
  `AXI_ASSIGN_FROM_RESP(axi_cpu, axi_cpu_resp)
  `AXI_ASSIGN_TO_REQ(axi_cfg_req, axi_cfg)
  `AXI_ASSIGN_FROM_RESP(axi_cfg, axi_cfg_resp)

  assign axi_cpu.aw_id = cpu_aw_id;
  assign axi_cpu.aw_addr = cpu_aw_addr;
  assign axi_cpu.aw_len = cpu_aw_len;
  assign axi_cpu.aw_size = cpu_aw_size;
  assign axi_cpu.aw_burst = cpu_aw_burst;
  assign axi_cpu.aw_user = cpu_aw_user;
  assign axi_cpu.aw_valid = cpu_aw_valid;
  assign cpu_aw_ready = axi_cpu.aw_ready;

  assign axi_cpu.w_data = cpu_w_data;
  assign axi_cpu.w_strb = cpu_w_strb;
  assign axi_cpu.w_last = cpu_w_last;
  assign axi_cpu.w_user = cpu_w_user;
  assign axi_cpu.w_valid = cpu_w_valid;
  assign cpu_w_ready = axi_cpu.w_ready;

  assign cpu_b_id = axi_cpu.b_id;
  assign cpu_b_resp = axi_cpu.b_resp;
  assign cpu_b_user = axi_cpu.b_user;
  assign cpu_b_valid = axi_cpu.b_valid;
  assign axi_cpu.b_ready = cpu_b_ready;

  assign axi_cpu.ar_id = cpu_ar_id;
  assign axi_cpu.ar_addr = cpu_ar_addr;
  assign axi_cpu.ar_len = cpu_ar_len;
  assign axi_cpu.ar_size = cpu_ar_size;
  assign axi_cpu.ar_burst = cpu_ar_burst;
  assign axi_cpu.ar_lock = '0;
  assign axi_cpu.ar_cache = '0;
  assign axi_cpu.ar_prot = '0;
  assign axi_cpu.ar_qos = '0;
  assign axi_cpu.ar_region = '0;
  assign axi_cpu.ar_user = cpu_ar_user;
  assign axi_cpu.ar_valid = cpu_ar_valid;
  assign cpu_ar_ready = axi_cpu.ar_ready;

  assign cpu_r_id = axi_cpu.r_id;
  assign cpu_r_data = axi_cpu.r_data;
  assign cpu_r_resp = axi_cpu.r_resp;
  assign cpu_r_last = axi_cpu.r_last;
  assign cpu_r_user = axi_cpu.r_user;
  assign cpu_r_valid = axi_cpu.r_valid;
  assign axi_cpu.r_ready = cpu_r_ready;

  assign axi_cfg.aw_id = cfg_aw_id;
  assign axi_cfg.aw_addr = cfg_aw_addr;
  assign axi_cfg.aw_len = cfg_aw_len;
  assign axi_cfg.aw_size = cfg_aw_size;
  assign axi_cfg.aw_burst = cfg_aw_burst;
  assign axi_cfg.aw_user = cfg_aw_user;
  assign axi_cfg.aw_valid = cfg_aw_valid;
  assign cfg_aw_ready = axi_cfg.aw_ready;

  assign axi_cfg.w_data = cfg_w_data;
  assign axi_cfg.w_strb = cfg_w_strb;
  assign axi_cfg.w_last = cfg_w_last;
  assign axi_cfg.w_user = cfg_w_user;
  assign axi_cfg.w_valid = cfg_w_valid;
  assign cfg_w_ready = axi_cfg.w_ready;

  assign cfg_b_id = axi_cfg.b_id;
  assign cfg_b_resp = axi_cfg.b_resp;
  assign cfg_b_user = axi_cfg.b_user;
  assign cfg_b_valid = axi_cfg.b_valid;
  assign axi_cfg.b_ready = cfg_b_ready;

  assign axi_cfg.ar_id = cfg_ar_id;
  assign axi_cfg.ar_addr = cfg_ar_addr;
  assign axi_cfg.ar_len = cfg_ar_len;
  assign axi_cfg.ar_size = cfg_ar_size;
  assign axi_cfg.ar_burst = cfg_ar_burst;
  assign axi_cfg.ar_lock = '0;
  assign axi_cfg.ar_cache = '0;
  assign axi_cfg.ar_prot = '0;
  assign axi_cfg.ar_qos = '0;
  assign axi_cfg.ar_region = '0;
  assign axi_cfg.ar_user = cfg_ar_user;
  assign axi_cfg.ar_valid = cfg_ar_valid;
  assign cfg_ar_ready = axi_cfg.ar_ready;

  assign cfg_r_id = axi_cfg.r_id;
  assign cfg_r_data = axi_cfg.r_data;
  assign cfg_r_resp = axi_cfg.r_resp;
  assign cfg_r_last = axi_cfg.r_last;
  assign cfg_r_user = axi_cfg.r_user;
  assign cfg_r_valid = axi_cfg.r_valid;
  assign axi_cfg.r_ready = cfg_r_ready;

  // mem_* pins <-> the memory-side bus
  assign mem_aw_id = axi_mem_req.aw.id;
  assign mem_aw_addr = axi_mem_req.aw.addr;
  assign mem_aw_len = axi_mem_req.aw.len;
  assign mem_aw_size = axi_mem_req.aw.size;
  assign mem_aw_burst = axi_mem_req.aw.burst;
  assign mem_aw_user = axi_mem_req.aw.user;
  assign mem_aw_valid = axi_mem_req.aw_valid;

  assign mem_w_data = axi_mem_req.w.data;
  assign mem_w_strb = axi_mem_req.w.strb;
  assign mem_w_last = axi_mem_req.w.last;
  assign mem_w_user = axi_mem_req.w.user;
  assign mem_w_valid = axi_mem_req.w_valid;

  assign mem_b_ready = axi_mem_req.b_ready;

  assign mem_ar_id = axi_mem_req.ar.id;
  assign mem_ar_addr = axi_mem_req.ar.addr;
  assign mem_ar_len = axi_mem_req.ar.len;
  assign mem_ar_size = axi_mem_req.ar.size;
  assign mem_ar_burst = axi_mem_req.ar.burst;
  assign mem_ar_user = axi_mem_req.ar.user;
  assign mem_ar_valid = axi_mem_req.ar_valid;

  assign mem_r_ready = axi_mem_req.r_ready;

  always_comb begin
    axi_mem_resp = '0;
    axi_mem_resp.aw_ready = mem_aw_ready;
    axi_mem_resp.w_ready = mem_w_ready;
    axi_mem_resp.b.id = mem_b_id;
    axi_mem_resp.b.resp = mem_b_resp;
    axi_mem_resp.b.user = mem_b_user;
    axi_mem_resp.b_valid = mem_b_valid;
    axi_mem_resp.ar_ready = mem_ar_ready;
    axi_mem_resp.r.id = mem_r_id;
    axi_mem_resp.r.data = mem_r_data;
    axi_mem_resp.r.resp = mem_r_resp;
    axi_mem_resp.r.last = mem_r_last;
    axi_mem_resp.r.user = mem_r_user;
    axi_mem_resp.r_valid = mem_r_valid;
  end

  axi_tagctrl_top #(
      .init_covered_base(DRAMMemBase),
      .init_covered_top(DRAMMemBase + DRAMMemLength),
      .init_tag_table_base(TagCacheMemBase),
      .init_start(INIT_START),
      .init_locked(INIT_LOCKED),
      .allow_resume(ALLOW_RESUME),
      .allow_flush_when_locked(ALLOW_FLUSH_WHEN_LOCKED),
      .root_flit_bits(ROOT_FLIT_BITS),
      .leaf_flit_bits(LEAF_FLIT_BITS),
      .grouping_factor(GROUPING_FACTOR),
      .cap_size(CapSize),
      .perf_counters(PerfCounters),
`ifdef TAGCTRL_ECC
      // SECDED ECC in the tag caches (DUT revisions with the ecc_en parameter only)
      .ecc_en(1'b1),
`endif
      .axi_id_width(AxiIdWidth),
      .axi_addr_width(AxiAddrWidth),
      .axi_data_width(AxiDataWidth),
      .axi_user_width(AxiUserWidth),
      .slv_req_t(axi_slv_req_t),
      .slv_resp_t(axi_slv_resp_t),
      .mst_req_t(axi_mst_req_t),
      .mst_resp_t(axi_mst_resp_t)
  ) i_axi_tagctrl_top (
      .clk_i,
      .rst_ni,
      .test_i(1'b0),
      .config_sub_req_i(axi_cfg_req),
      .config_sub_resp_o(axi_cfg_resp),
      .tagged_sub_req_i(axi_cpu_req),
      .tagged_sub_resp_o(axi_cpu_resp),
      .untagged_mgr_req_o(axi_mem_req),
      .untagged_mgr_resp_i(axi_mem_resp)
  );
endmodule
