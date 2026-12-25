# zgpu on the AMD ZCU104 (xczu7ev-ffvc1156-2-e): project, block design, bitstream, reports.
#
#   vivado -mode batch -nojournal -source build_bd.tcl -tclargs RTL_DIR OUT_DIR [JOBS]
#   (normally through build.sh, which adds the log)
#
# RTL_DIR  holds zgpu_axi.v (plain Verilog-2001 top, SPEC.md section 5) and any inner modules
#          (*.v, *.sv, headers *.vh / *.svh, memory images *.mem). Not recursive. Files named
#          tb_* or *_tb.v / *_tb.sv are left out (testbenches).
# OUT_DIR  receives:
#   vivado/zgpu_zcu104.xpr   the project (block design zgpu_bd, top zgpu_bd_wrapper)
#   reports/                 post-synthesis and post-route reports
#   zgpu_zcu104.bit          the bitstream (copied from the impl_1 run)
#   zgpu_zcu104.xsa          the hardware platform (write_hw_platform -fixed -include_bit)
#   zgpu_bd_export.tcl       write_bd_tcl of the block design, for the record
#   SUMMARY.txt              timing, utilisation, clock, bitstream size and sha256
# JOBS     parallel jobs for the runs (default 4)
# Optional environment: ZGPU_SYNTH_STRATEGY, ZGPU_IMPL_STRATEGY (Vivado run strategy names).
#
# Block design zgpu_bd:
#   ps       zynq_ultra_ps_e with the ZCU104 board preset. Only M_AXI_HPM0_FPD (32-bit data)
#            is on; every other PS master and slave port is off. pl_clk0 requested at 150 MHz.
#            pl_ps_irq0 on.
#   rst_pl0  proc_sys_reset on pl_clk0 from pl_resetn0
#   sc       AXI SmartConnect, 1 SI x 1 MI, HPM0_FPD (AXI4, 32-bit) to the AXI4-Lite slave
#   zgpu     module reference zgpu_axi (s_axi at 0xA000_0000, 1 MB), irq to pl_ps_irq0
# Exit codes: 0 all good, 1 a Tcl error (flow failure), 2 bitstream written but timing not met.

set part  xczu7ev-ffvc1156-2-e
set board xilinx.com:zcu104:part0:1.1
set pname zgpu_zcu104
set bdname zgpu_bd
set ZGPU_BASE 0xA0000000
set ZGPU_RANGE 1M
set PL0_MHZ 150

if {[llength $argv] < 2} { error "usage: -tclargs RTL_DIR OUT_DIR \[JOBS\]" }
set rtl  [file normalize [lindex $argv 0]]
set out  [file normalize [lindex $argv 1]]
set jobs [expr {[llength $argv] > 2 ? [lindex $argv 2] : 4}]
set proj $out/vivado
set rpt  $out/reports
file mkdir $out $rpt
puts "ZGPU_FLOW rtl_dir $rtl"
puts "ZGPU_FLOW out_dir $out"
puts "ZGPU_FLOW jobs $jobs"
puts "ZGPU_FLOW vivado [version -short]"

proc ip_vlnv {name} {
  set defs [lsort -decreasing [get_ipdefs -all "xilinx.com:ip:${name}:*"]]
  if {[llength $defs] == 0} { error "IP $name not found in this Vivado installation" }
  return [lindex $defs 0]
}
# a block-design RANGE as bytes ("1M", "64K" or a number)
proc range_bytes {r} {
  if {[string is wideinteger -strict $r]} { return $r }
  if {[regexp {^([0-9]+)\s*([KMG])$} $r -> n u]} {
    return [expr {wide($n) * [dict get {K 1024 M 1048576 G 1073741824} $u]}]
  }
  error "range '$r' not understood"
}
proc hdr {msg} { puts "ZGPU_STEP ---- $msg ([clock format [clock seconds] -format {%Y-%m-%d %H:%M:%S}])" }

# ------------------------------------------------------------------ the RTL files
hdr "collect RTL"
if {![file isdirectory $rtl]} { error "RTL_DIR $rtl is not a directory" }
if {![file exists $rtl/zgpu_axi.v]} { error "$rtl/zgpu_axi.v is missing (SPEC.md section 5: the top is rtl/zgpu_axi.v)" }
set fh [open $rtl/zgpu_axi.v r]; set topsrc [read $fh]; close $fh
if {![regexp {(?n)^\s*module\s+zgpu_axi\M} $topsrc]} { error "$rtl/zgpu_axi.v does not declare module zgpu_axi" }
set hdl {}; set hdrs {}; set mems {}; set skipped {}
foreach f [lsort [glob -nocomplain -types f -directory $rtl *]] {
  set t [file tail $f]
  if {[regexp {^tb_|_tb\.s?v$} $t]} { lappend skipped $t; continue }
  switch -glob -- $t {
    *.v - *.sv     { lappend hdl $f }
    *.vh - *.svh   { lappend hdrs $f }
    *.mem          { lappend mems $f }
    default        { lappend skipped $t }
  }
}
foreach f $hdl  { puts "ZGPU_RTL hdl    $f" }
foreach f $hdrs { puts "ZGPU_RTL header $f" }
foreach f $mems { puts "ZGPU_RTL mem    $f" }
foreach f $skipped { puts "ZGPU_RTL skipped $f" }

# ------------------------------------------------------------------ the project
hdr "create project"
if {[lsearch -exact [get_board_parts -quiet *zcu104*] $board] < 0} {
  error "board part $board is not installed (found: [get_board_parts -quiet *zcu104*])"
}
create_project -force $pname $proj -part $part
set_property board_part $board [current_project]
set_property target_language Verilog [current_project]
set_property default_lib xil_defaultlib [current_project]
puts "ZGPU_FLOW board_part [get_property board_part [current_project]] part [get_property part [current_project]]"

add_files -norecurse -fileset sources_1 $hdl
foreach f $hdl {
  if {[file extension $f] eq ".sv"} { set_property file_type SystemVerilog [get_files $f] }
}
if {[file extension $rtl/zgpu_axi.v] eq ".v"} { set_property file_type Verilog [get_files $rtl/zgpu_axi.v] }
if {[llength $hdrs]} {
  add_files -norecurse -fileset sources_1 $hdrs
  foreach f $hdrs { set_property file_type {Verilog Header} [get_files $f] }
}
if {[llength $mems]} { add_files -norecurse -fileset sources_1 $mems }
set_property include_dirs [list $rtl] [get_filesets sources_1]
# SYNTHESIS: lets the RTL keep simulation-only code under `ifndef SYNTHESIS
set_property verilog_define {SYNTHESIS} [get_filesets sources_1]
update_compile_order -fileset sources_1

# ------------------------------------------------------------------ block design
hdr "block design $bdname"
create_bd_design $bdname
current_bd_design $bdname

# the PS with the board preset, then only HPM0_FPD (32-bit) and pl_clk0 at 150 MHz
set ps [create_bd_cell -type ip -vlnv [ip_vlnv zynq_ultra_ps_e] ps]
apply_bd_automation -rule xilinx.com:bd_rule:zynq_ultra_ps_e -config {apply_board_preset "1"} $ps
set_property -dict [list \
  CONFIG.PSU__USE__M_AXI_GP0 {1} CONFIG.PSU__MAXIGP0__DATA_WIDTH {32} \
  CONFIG.PSU__USE__M_AXI_GP1 {0} CONFIG.PSU__USE__M_AXI_GP2 {0} \
  CONFIG.PSU__USE__S_AXI_GP0 {0} CONFIG.PSU__USE__S_AXI_GP1 {0} CONFIG.PSU__USE__S_AXI_GP2 {0} \
  CONFIG.PSU__USE__S_AXI_GP3 {0} CONFIG.PSU__USE__S_AXI_GP4 {0} CONFIG.PSU__USE__S_AXI_GP5 {0} \
  CONFIG.PSU__USE__S_AXI_GP6 {0} CONFIG.PSU__USE__S_AXI_ACP {0} CONFIG.PSU__USE__S_AXI_ACE {0} \
  CONFIG.PSU__FPGA_PL0_ENABLE {1} CONFIG.PSU__CRL_APB__PL0_REF_CTRL__FREQMHZ $PL0_MHZ \
  CONFIG.PSU__FPGA_PL1_ENABLE {0} CONFIG.PSU__FPGA_PL2_ENABLE {0} CONFIG.PSU__FPGA_PL3_ENABLE {0} \
  CONFIG.PSU__USE__IRQ0 {1} CONFIG.PSU__USE__IRQ1 {0} \
] $ps
set pl0_act [get_property CONFIG.PSU__CRL_APB__PL0_REF_CTRL__ACT_FREQMHZ $ps]
set pl0_hz  [get_property CONFIG.FREQ_HZ [get_bd_pins ps/pl_clk0]]
puts "ZGPU_CLOCK pl_clk0 requested $PL0_MHZ MHz, actual $pl0_act MHz (FREQ_HZ $pl0_hz,\
  source [get_property CONFIG.PSU__CRL_APB__PL0_REF_CTRL__SRCSEL $ps],\
  divisors [get_property CONFIG.PSU__CRL_APB__PL0_REF_CTRL__DIVISOR0 $ps] x [get_property CONFIG.PSU__CRL_APB__PL0_REF_CTRL__DIVISOR1 $ps])"
if {abs($pl0_act - $PL0_MHZ) > 1.0} { error "pl_clk0 is $pl0_act MHz, more than 1 MHz from $PL0_MHZ MHz" }
puts "ZGPU_PS HPM0_FPD data width [get_property CONFIG.PSU__MAXIGP0__DATA_WIDTH $ps]"
set ps_axi {}
foreach p [lsort [get_bd_intf_pins -of_objects $ps]] {
  puts "ZGPU_PS interface [get_property NAME $p] [get_property MODE $p] [get_property VLNV $p]"
  if {[string match *aximm* [get_property VLNV $p]]} { lappend ps_axi [get_property NAME $p] }
}
if {$ps_axi ne {M_AXI_HPM0_FPD}} { error "PS AXI ports are '$ps_axi', expected only M_AXI_HPM0_FPD" }
foreach clkp {pl_clk1 pl_clk2 pl_clk3} {
  if {[get_bd_pins -quiet ps/$clkp] ne ""} { error "ps/$clkp is enabled; only pl_clk0 should be" }
}

# reset, SmartConnect, the GPU
set rst [create_bd_cell -type ip -vlnv [ip_vlnv proc_sys_reset] rst_pl0]
set sc  [create_bd_cell -type ip -vlnv [ip_vlnv smartconnect] sc]
set_property -dict [list CONFIG.NUM_SI {1} CONFIG.NUM_MI {1} CONFIG.NUM_CLKS {1}] $sc
set zg  [create_bd_cell -type module -reference zgpu_axi zgpu]

# what the module reference inferred from the port names (SPEC.md section 5)
set sax [get_bd_intf_pins -quiet -of_objects $zg -filter {MODE == Slave}]
if {[llength $sax] != 1} { error "zgpu: expected one inferred AXI slave interface, found '$sax'" }
set sname [get_property NAME $sax]
foreach k {PROTOCOL ADDR_WIDTH DATA_WIDTH} { set zi($k) [get_property CONFIG.$k $sax] }
puts "ZGPU_IF slave $sname vlnv [get_property VLNV $sax] protocol $zi(PROTOCOL) addr $zi(ADDR_WIDTH) data $zi(DATA_WIDTH)"
if {$zi(PROTOCOL) ne "AXI4LITE" || $zi(ADDR_WIDTH) != 20 || $zi(DATA_WIDTH) != 32} {
  error "zgpu/$sname: protocol $zi(PROTOCOL), addr $zi(ADDR_WIDTH), data $zi(DATA_WIDTH); expected AXI4LITE, 20, 32"
}
foreach pn {aclk aresetn irq} {
  set p [get_bd_pins -quiet zgpu/$pn]
  if {$p eq ""} { error "zgpu has no pin $pn (SPEC.md section 5)" }
  puts "ZGPU_IF pin $pn type [get_property TYPE $p] dir [get_property DIR $p]"
}
set abus [get_property CONFIG.ASSOCIATED_BUSIF [get_bd_pins zgpu/aclk]]
set arst [get_property CONFIG.ASSOCIATED_RESET [get_bd_pins zgpu/aclk]]
set apol [get_property CONFIG.POLARITY [get_bd_pins zgpu/aresetn]]
puts "ZGPU_IF aclk ASSOCIATED_BUSIF '$abus' ASSOCIATED_RESET '$arst'; aresetn POLARITY '$apol'"
if {[lsearch -exact [split $abus :] $sname] < 0} { error "zgpu/aclk is not associated with $sname" }
if {$apol ne "ACTIVE_LOW"} { error "zgpu/aresetn polarity is '$apol', expected ACTIVE_LOW" }

# clock and reset
connect_bd_net [get_bd_pins ps/pl_clk0] [get_bd_pins ps/maxihpm0_fpd_aclk] \
  [get_bd_pins rst_pl0/slowest_sync_clk] [get_bd_pins sc/aclk] [get_bd_pins zgpu/aclk]
connect_bd_net [get_bd_pins ps/pl_resetn0] [get_bd_pins rst_pl0/ext_reset_in]
connect_bd_net [get_bd_pins rst_pl0/interconnect_aresetn] [get_bd_pins sc/aresetn]
connect_bd_net [get_bd_pins rst_pl0/peripheral_aresetn] [get_bd_pins zgpu/aresetn]
# the bus and the interrupt
connect_bd_intf_net [get_bd_intf_pins ps/M_AXI_HPM0_FPD] [get_bd_intf_pins sc/S00_AXI]
connect_bd_intf_net [get_bd_intf_pins sc/M00_AXI] $sax
connect_bd_net [get_bd_pins zgpu/irq] [get_bd_pins ps/pl_ps_irq0]

# address map: the GPU's 1 MB window at 0xA000_0000 in the PS's view
set psd [get_bd_addr_spaces ps/Data]
set zseg [get_bd_addr_segs -of_objects $sax]
if {[llength $zseg] != 1} { error "zgpu/$sname: expected one slave segment, found '$zseg'" }
assign_bd_address -offset $ZGPU_BASE -range $ZGPU_RANGE -target_address_space $psd $zseg -force

regenerate_bd_layout
set vrc [catch {validate_bd_design} vmsg]
puts "ZGPU_VALIDATE rc $vrc $vmsg"
if {$vrc} { error "validate_bd_design failed: $vmsg" }

# checks after validation (parameters have propagated)
set zhz [get_property CONFIG.FREQ_HZ [get_bd_pins zgpu/aclk]]
puts "ZGPU_CLOCK zgpu/aclk FREQ_HZ $zhz"
if {$zhz != $pl0_hz} { error "zgpu/aclk FREQ_HZ $zhz differs from pl_clk0 $pl0_hz" }
puts "ZGPU_ADDR get_bd_addr_segs: [lsort [get_bd_addr_segs]]"
set nseg 0
foreach s [get_bd_addr_segs -of_objects $psd] {
  set off [get_property OFFSET $s]; set rng [range_bytes [get_property RANGE $s]]
  puts "ZGPU_ADDR [get_property NAME $psd]: $s offset $off range [get_property RANGE $s] ($rng bytes) slave [get_bd_addr_segs -of_objects $s]"
  incr nseg
  set zoff $off; set zrng $rng
}
if {$nseg != 1} { error "ps/Data has $nseg mapped segments, expected 1 (the GPU)" }
if {$zoff != $ZGPU_BASE || $zrng != 1048576} { error "GPU window at $zoff range $zrng, expected $ZGPU_BASE range 1048576" }
puts "ZGPU_ADDR OK zgpu/$sname at [format 0x%08X $zoff], [expr {$zrng / 1024}] KB, last byte [format 0x%08X [expr {$zoff + $zrng - 1}]]"
puts "ZGPU_IRQ pl_ps_irq0 net [get_bd_nets -of_objects [get_bd_pins ps/pl_ps_irq0]] driver zgpu/irq"
foreach c [lsort [get_bd_cells]] { puts "ZGPU_BD_CELL $c [get_property VLNV $c]" }
save_bd_design
write_bd_tcl -force $out/zgpu_bd_export.tcl
puts "ZGPU_BD_VALIDATED"

# global synthesis: the whole block design in synth_1 (no out-of-context IP runs), so the
# module reference sees the project's SYNTHESIS define and the run's strategy
set bdf [get_files $bdname.bd]
set_property synth_checkpoint_mode None $bdf
generate_target all $bdf
set wrapper [make_wrapper -files $bdf -top]
if {![file exists $wrapper]} {
  set wrapper [lindex [glob -nocomplain $proj/$pname.gen/sources_1/bd/$bdname/hdl/${bdname}_wrapper.v] 0]
}
add_files -norecurse -fileset sources_1 $wrapper
set_property top ${bdname}_wrapper [get_filesets sources_1]
update_compile_order -fileset sources_1
puts "ZGPU_FLOW top [get_property top [get_filesets sources_1]] wrapper $wrapper"

if {[info exists ::env(ZGPU_SYNTH_STRATEGY)] && $::env(ZGPU_SYNTH_STRATEGY) ne ""} {
  set_property strategy $::env(ZGPU_SYNTH_STRATEGY) [get_runs synth_1]
}
if {[info exists ::env(ZGPU_IMPL_STRATEGY)] && $::env(ZGPU_IMPL_STRATEGY) ne ""} {
  set_property strategy $::env(ZGPU_IMPL_STRATEGY) [get_runs impl_1]
}
puts "ZGPU_FLOW synth strategy '[get_property strategy [get_runs synth_1]]', impl strategy '[get_property strategy [get_runs impl_1]]'"

# ------------------------------------------------------------------ synthesis
hdr "synthesis"
launch_runs synth_1 -jobs $jobs
wait_on_run synth_1
puts "ZGPU_SYNTH status '[get_property STATUS [get_runs synth_1]]' progress [get_property PROGRESS [get_runs synth_1]]"
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} { error "synthesis failed: see $proj/$pname.runs/synth_1/runme.log" }
open_run synth_1 -name synth_1
report_utilization -file $rpt/post_synth_utilization.rpt
report_utilization -hierarchical -file $rpt/post_synth_utilization_hier.rpt
report_timing_summary -max_paths 10 -file $rpt/post_synth_timing_summary.rpt
puts "ZGPU_SYNTH WNS (estimate) [get_property SLACK [lindex [get_timing_paths -max_paths 1 -nworst 1 -setup] 0]] ns"
close_design

# ------------------------------------------------------------------ implementation + bitstream
hdr "implementation and bitstream"
launch_runs impl_1 -to_step write_bitstream -jobs $jobs
wait_on_run impl_1
puts "ZGPU_IMPL status '[get_property STATUS [get_runs impl_1]]' progress [get_property PROGRESS [get_runs impl_1]]"
if {[get_property PROGRESS [get_runs impl_1]] ne "100%"} { error "implementation failed: see $proj/$pname.runs/impl_1/runme.log" }
set impldir [get_property DIRECTORY [get_runs impl_1]]
set runbit [lindex [glob -nocomplain $impldir/*.bit] 0]
if {$runbit eq ""} { error "no bitstream in $impldir" }
open_run impl_1 -name impl_1

hdr "reports"
report_timing_summary -max_paths 20 -report_unconstrained -warn_on_violation -file $rpt/timing_summary.rpt
report_utilization -file $rpt/utilization.rpt
report_utilization -hierarchical -file $rpt/utilization_hier.rpt
report_clocks -file $rpt/clocks.rpt
report_clock_interaction -file $rpt/clock_interaction.rpt
report_drc -file $rpt/drc.rpt
report_methodology -file $rpt/methodology.rpt

# timing: the Design Timing Summary row of the report
set ts [report_timing_summary -no_detailed_paths -return_string]
set met [string match "*All user specified timing constraints are met.*" $ts]
set row {}
set i [string first "Design Timing Summary" $ts]
if {$i >= 0} {
  foreach l [split [string range $ts $i end] "\n"] {
    set f [regexp -all -inline {\S+} $l]
    if {[llength $f] == 12 && [string is double -strict [lindex $f 0]]} { set row $f; break }
  }
}
if {[llength $row] != 12} { error "could not read the Design Timing Summary row" }
lassign $row wns tns tns_fail tns_tot whs ths ths_fail ths_tot wpws tpws tpws_fail tpws_tot

# utilisation: the summary tables of report_utilization
set us [report_utilization -return_string]
proc util_used {txt name} {
  if {[regexp -line "^\\|\\s*${name}\\*?\\s*\\|\\s*(\[0-9.\]+)\\s*\\|" $txt -> v]} { return $v }
  return "n/a"
}
set u_lut  [util_used $us {CLB LUTs}]
set u_ff   [util_used $us {CLB Registers}]
set u_bram [util_used $us {Block RAM Tile}]
set u_uram [util_used $us {URAM}]
set u_dsp  [util_used $us {DSPs}]

# clocks as implemented
set clkinfo {}
foreach c [get_clocks] {
  set per [get_property PERIOD $c]
  lappend clkinfo [format "%s period %.3f ns (%.3f MHz)" $c $per [expr {1000.0 / $per}]]
  puts "ZGPU_CLOCK implemented $c period $per ns"
}

# bitstream, hardware platform
file copy -force $runbit $out/$pname.bit
write_hw_platform -fixed -include_bit -force -file $out/$pname.xsa
set bit $out/$pname.bit
set bitsize [file size $bit]
set sha [lindex [exec sha256sum $bit] 0]
set xsasize [file size $out/$pname.xsa]

# critical warnings in the runs
proc cw_count {f} {
  if {![file exists $f]} { return "n/a" }
  set fh [open $f r]; set t [read $fh]; close $fh
  return [llength [regexp -all -inline -line {^CRITICAL WARNING:.*$} $t]]
}
set cw_s [cw_count $proj/$pname.runs/synth_1/runme.log]
set cw_i [cw_count $impldir/runme.log]

set stamp [clock format [clock seconds] -format {%Y-%m-%d %H:%M:%S}]
set fh [open $out/SUMMARY.txt w]
puts $fh "zgpu ZCU104 build summary ($stamp)"
puts $fh "rtl_dir           $rtl"
puts $fh "part / board      $part / $board"
puts $fh "timing            [expr {$met ? {all user specified timing constraints are met} : {TIMING NOT MET}}]"
puts $fh "WNS               $wns ns"
puts $fh "TNS               $tns ns"
puts $fh "setup failing     $tns_fail of $tns_tot endpoints"
puts $fh "WHS               $whs ns"
puts $fh "THS               $ths ns"
puts $fh "hold failing      $ths_fail of $ths_tot endpoints"
puts $fh "WPWS              $wpws ns (pulse width failing $tpws_fail of $tpws_tot)"
puts $fh "LUT               $u_lut"
puts $fh "FF                $u_ff"
puts $fh "BRAM tiles        $u_bram"
puts $fh "URAM              $u_uram"
puts $fh "DSP               $u_dsp"
puts $fh "pl_clk0           requested $PL0_MHZ MHz, actual $pl0_act MHz (FREQ_HZ $pl0_hz)"
foreach c $clkinfo { puts $fh "clock             $c" }
puts $fh "zgpu window       [format 0x%08X $zoff] to [format 0x%08X [expr {$zoff + $zrng - 1}]] (1 MB), M_AXI_HPM0_FPD 32-bit"
puts $fh "interrupt         zgpu/irq to pl_ps_irq0"
puts $fh "bitstream         $bit"
puts $fh "bitstream size    $bitsize bytes"
puts $fh "bitstream sha256  $sha"
puts $fh "xsa               $out/$pname.xsa ($xsasize bytes)"
puts $fh "critical warnings synth_1 $cw_s, impl_1 $cw_i (runme.log)"
puts $fh "reports           $rpt"
close $fh
puts "ZGPU_SUMMARY_BEGIN"
puts [exec cat $out/SUMMARY.txt]
puts "ZGPU_SUMMARY_END"
close_project
if {!$met} {
  puts "ZGPU_RESULT TIMING_NOT_MET (bitstream written; see $rpt/timing_summary.rpt)"
  exit 2
}
puts "ZGPU_RESULT PASS"
