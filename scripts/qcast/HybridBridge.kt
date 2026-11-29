package poqi.qcast

import quantum.algorithm.OnlineAlgorithm
import quantum.algorithm.PickedPath
import quantum.topo.Link
import quantum.topo.Node
import quantum.topo.Topo
import java.io.StringWriter
import java.util.Base64

/** One native allocation on a clean residual topology, followed by one outcome reveal. */
object HybridBridge {
    private fun json(v: Any?): String = when (v) {
        is String -> "\"" + v.replace("\\", "\\\\").replace("\"", "\\\"") + "\""
        is Number, is Boolean -> v.toString()
        is Map<*, *> -> v.entries.joinToString(",", "{", "}") { json(it.key) + ":" + json(it.value) }
        is Iterable<*> -> v.joinToString(",", "[", "]") { json(it) }
        else -> error("Invalid response value")
    }

    private fun path(p: PickedPath): Map<String, Any> = mapOf(
        "nodes" to p.third.map { it.id }, "width" to p.second, "score" to p.first)

    private class Slot(config: String, pairText: String) {
        val topo = Topo(config)
        val algorithm = OnlineAlgorithm(topo, true)
        val pairs = if (pairText.isEmpty()) emptyList() else pairText.split(';').map { pair ->
            val v = pair.split(',').map { it.toInt() }
            require(v.size == 2 && v[0] in topo.nodes.indices && v[1] in topo.nodes.indices && v[0] < v[1])
            v
        }
        init {
            require(topo.q == 1.0 && topo.isClean() && pairs.distinct() == pairs)
            require(topo.nodes.all { it.nQubits >= 0 })
            algorithm.prepare()
            algorithm.logWriter = StringWriter().buffered()
            algorithm.srcDstPairs.addAll(pairs.map { topo.nodes[it[0]] to topo.nodes[it[1]] })
            algorithm.P2()
        }
        val assigned = topo.links.indices.filter { topo.links[it].assigned }
        val occupancy = topo.nodes.map { n ->
            val used = n.links.count { it.assigned }
            check(used == n.nQubits - n.remainingQubits && used <= n.nQubits)
            used
        }
        val allocation = mapOf(
            "assigned" to assigned, "occupancy" to occupancy, "major_paths" to algorithm.majorPaths.map { path(it) },
            "recovery_paths" to algorithm.majorPaths.flatMap { major ->
                algorithm.recoveryPaths[major]!!.map { mapOf("major" to major.third.map { it.id }, "path" to path(it)) }
            })

        /** Traverse from each surviving endpoint, recording each physical path in ascending endpoint order. */
        fun resolve(bits: String): Map<String, Any> {
            require(bits.length == assigned.size && bits.all { it == '0' || it == '1' })
            val successful = assigned.filterIndexed { index, _ -> bits[index] == '1' }
            val successfulSet = successful.toSet()
            topo.links.forEachIndexed { i, link -> link.entangled = i in successfulSet }
            algorithm.P4()
            val outputs = mutableMapOf<List<Int>, MutableList<List<Int>>>()
            val laneId = topo.links.withIndex().associate { it.value to it.index }
            val connections = topo.nodes.associateWith { node ->
                val inputs = mutableMapOf<Link, Link>()
                node.internalLinks.forEach { (a, b) ->
                    check(a != b && a.entangled && b.entangled && a.swappedAt(node) && b.swappedAt(node))
                    check(inputs.put(a, b) == null && inputs.put(b, a) == null)
                }
                check(node.links.count { it.swappedAt(node) } == inputs.size)
                inputs
            }
            for (source in topo.nodes) {
                for (first in source.links.filter { it.entangled && !it.swappedAt(source) }) {
                    var node: Node = source
                    var link: Link = first
                    val walked = mutableListOf<Int>()
                    do {
                        val lane = laneId.getValue(link)
                        check(lane !in walked)
                        walked.add(lane)
                        node = link.theOtherEndOf(node)
                        val next = connections.getValue(node)[link] ?: break
                        link = next
                    } while (true)
                    if (source.id < node.id) outputs.getOrPut(listOf(source.id, node.id)) { mutableListOf() }.add(walked)
                }
            }
            val paths = outputs.values.flatten()
            val swaps = topo.nodes.sumBy { it.internalLinks.size }
            check(paths.flatten().sorted() == successful && paths.size + swaps == successful.size)
            fun record(pair: List<Int>): Map<String, Any> {
                val physical = outputs[pair].orEmpty()
                return mapOf("pair" to pair, "count" to physical.size, "paths" to physical)
            }
            val all = topo.nodes.flatMap { a -> (a.id + 1 until topo.n).map { b -> record(listOf(a.id, b)) } }
            val author = pairs.map { topo.getEstablishedEntanglements(topo.nodes[it[0]], topo.nodes[it[1]]).size }
            val result = allocation + mapOf(
                "successful" to successful, "swaps" to swaps, "all_pairs" to all,
                "remaining_pairs_before_service" to paths.size, "total_remaining_pairs" to paths.size,
                "delivered" to pairs.mapIndexed { i, pair -> record(pair) + ("author_count" to author[i]) },
                "author_counts" to author,
                "author_accounting_discrepancy" to pairs.indices.any { outputs[pairs[it]].orEmpty().size != author[it] },
                "successful_swap_inputs" to topo.nodes.flatMap { n -> n.internalLinks.map { (a,b) ->
                    mapOf("node" to n.id, "channels" to listOf(laneId.getValue(a), laneId.getValue(b))) } },
                "post_p4_channels" to topo.links.mapIndexed { i, l ->
                    mapOf("channel" to i, "s1" to l.s1, "s2" to l.s2, "utilized" to l.utilized) },
                "recovery_use" to algorithm.majorPaths.flatMap { major -> algorithm.pathToRecoveryPaths[major].map {
                    mapOf("nodes" to it.path.map { n -> n.id }, "width" to it.width,
                        "available" to it.available, "taken" to it.taken) } })
            topo.clearEntanglements()
            check(topo.isClean() && topo.links.none { it.utilized })
            return result + ("reset_clean" to true)
        }
    }

    @JvmStatic fun main(args: Array<String>) {
        var slot: Slot? = null
        System.`in`.bufferedReader().forEachLine { line ->
            val fields = line.split('\t')
            val response: Any = when (fields.first()) {
                "PLAN" -> {
                    require(fields.size == 3 && slot == null)
                    val config = String(Base64.getDecoder().decode(fields[1]), Charsets.UTF_8)
                    slot = Slot(config, fields[2])
                    slot!!.allocation
                }
                "RESOLVE" -> {
                    require(fields.size == 2)
                    val result = checkNotNull(slot).resolve(fields[1])
                    slot = null
                    result
                }
                "EXIT" -> kotlin.system.exitProcess(0)
                else -> error("Unknown command")
            }
            println(json(response))
            System.out.flush()
        }
    }
}
