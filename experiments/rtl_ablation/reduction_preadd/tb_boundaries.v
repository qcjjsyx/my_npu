`timescale 1ns/1ps

// Additional Icarus root observing the unchanged full-core testbench.
module tb_reduction_boundaries;
    integer cycle;
    always @(negedge tb_new_arch_mac_core.rst_n) begin
        #1;
        if ({tb_new_arch_mac_core.dut.forward.r_valid,
             tb_new_arch_mac_core.dut.forward.r_meta[7],
             tb_new_arch_mac_core.dut.forward.n_a, tb_new_arch_mac_core.dut.forward.n_b,
             tb_new_arch_mac_core.dut.forward.sum_e_a, tb_new_arch_mac_core.dut.forward.sum_e_b,
             tb_new_arch_mac_core.dut.forward.sum_h_a,
             tb_new_arch_mac_core.dut.forward.sum_h_b} !== 137'd0) begin
            $display("FAIL R_SUM asynchronous reset");
            $finish;
        end
    end

    always @(posedge tb_new_arch_mac_core.clk) begin
        cycle = tb_new_arch_mac_core.cycle;
        #2;
        $display("S %0d %h %h %h %h %h %h %h %h", cycle,
                 tb_new_arch_mac_core.dut.forward.r_valid[7],
                 tb_new_arch_mac_core.dut.forward.r_meta[7],
                 tb_new_arch_mac_core.dut.forward.n_a,
                 tb_new_arch_mac_core.dut.forward.sum_e_a,
                 tb_new_arch_mac_core.dut.forward.sum_h_a,
                 tb_new_arch_mac_core.dut.forward.n_b,
                 tb_new_arch_mac_core.dut.forward.sum_e_b,
                 tb_new_arch_mac_core.dut.forward.sum_h_b);
        if (tb_new_arch_mac_core.dut.forward.r_valid[2])
            $display("R_PROD %0d %h %h %h %h %h %h", cycle,
                     tb_new_arch_mac_core.dut.forward.r_meta[2],
                     tb_new_arch_mac_core.dut.forward.r_h_a[2],
                     tb_new_arch_mac_core.dut.forward.r_h_b[2],
                     tb_new_arch_mac_core.dut.forward.prod,
                     tb_new_arch_mac_core.dut.forward.q0,
                     tb_new_arch_mac_core.dut.forward.q1);
        if (tb_new_arch_mac_core.dut.forward.r_valid[3])
            $display("R_MAX %0d %h %h %h %h %h %h %h %h %h %h %h %h", cycle,
                     tb_new_arch_mac_core.dut.forward.r_meta[3],
                     tb_new_arch_mac_core.dut.forward.r_h_a[3],
                     tb_new_arch_mac_core.dut.forward.r_h_b[3],
                     tb_new_arch_mac_core.dut.forward.align.r_prod,
                     tb_new_arch_mac_core.dut.forward.align.r_q0,
                     tb_new_arch_mac_core.dut.forward.align.r_q1,
                     tb_new_arch_mac_core.dut.forward.align.r_nz_a,
                     tb_new_arch_mac_core.dut.forward.align.r_nz_b,
                     tb_new_arch_mac_core.dut.forward.align.r_max_a,
                     tb_new_arch_mac_core.dut.forward.align.r_max_b,
                     tb_new_arch_mac_core.dut.forward.align.r_any_a,
                     tb_new_arch_mac_core.dut.forward.align.r_any_b);
    end
endmodule
